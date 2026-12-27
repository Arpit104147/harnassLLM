"""Operating systems, processors and databases: who runs next, what stays in memory, and what fits where."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from harnass.engine.animation_board import WIDTH, Board, Net, Plot, Row, Table, number
from harnass.engine.animation_methods.base import Ask, method


@dataclass
class _Job:
    name: str
    arrive: int
    burst: int
    rank: int
    left: int = 0
    end: int = 0


Slice = tuple[_Job | None, int, int, str]


def _jobs(ask: Ask) -> list[_Job]:
    burst = ask.numbers([], name=r"bursts?(?: times?)?", most=7, least=2, low=1, high=40) or ask.numbers([5, 3, 8, 2], most=7, low=1, high=40)
    n = len(burst)
    arrive = ask.numbers([], name=r"arrivals?(?: times?)?", most=7, least=2, low=0, high=60)
    rank = ask.numbers([], name=r"priorit(?:y|ies)", most=7, least=2, low=0, high=99)
    if len(arrive) != n:
        arrive = list(range(n)) if burst == [5, 3, 8, 2] else [0] * n
    if len(rank) != n:
        rank = [2, 1, 4, 3, 5, 7, 6][:n]
    return [_Job(f"P{i + 1}", int(a), int(b), int(r), int(b)) for i, (a, b, r) in enumerate(zip(arrive, burst, rank, strict=True))]


def _gantt(b: Board, jobs: list[_Job], slices: list[Slice], begin: str, end: str, *, ranks: bool = False) -> None:
    """Show who has the processor, slice by slice, and how long everybody waited."""
    head = ["comes at", "needs", *(["priority"] if ranks else []), "left", "waited"]
    table = Table(b, "t", len(jobs), len(head), y=16, w=92, h=30, head=head, side=[j.name for j in jobs], side_w=56)
    left, waited = len(head) - 2, len(head) - 1
    for r, job in enumerate(jobs):
        for c, value in enumerate([job.arrive, job.burst, *([job.rank] if ranks else []), job.burst]):
            table.set(r, c, value)
    total = max(e for _, _, e, _ in slices)
    unit, x0, y = 660 / total, 50, table.bottom + 42
    b.text("g0", x0, y + 58, 0, "faint", 12)
    b.line("gl", x0, y + 42, x0 + 660, y + 42, tone="axis")
    b.step("Who may go first?", begin)
    rest = {job.name: job.burst for job in jobs}
    for k, (job, start, stop, why) in enumerate(slices):
        name = job.name if job else "idle"
        b.box(f"g{k}", x0 + start * unit, y, (stop - start) * unit - 1, 38, name if job else "–", "soft" if job else "head", deep=False)
        b.text(f"e{k}", x0 + stop * unit, y + 58, stop, "faint", 12)
        b.look(f"g{k}")
        if job:
            r = jobs.index(job)
            rest[name] -= stop - start
            table.set(r, left, rest[name])
            table.look((r, left))
            if not rest[name]:
                table.set(r, waited, stop - job.arrive - job.burst)
                b.tone("done", f"ts{r}")
        b.step(f"{start} to {stop}: {name}" if job else f"{start} to {stop}: nobody", why, minor=k > 9)
        if job and not rest[name]:
            job.end = stop
    wait = sum(j.end - j.arrive - j.burst for j in jobs) / len(jobs)
    turn = sum(j.end - j.arrive for j in jobs) / len(jobs)
    b.result({"Average waiting time": round(wait, 2), "Average turnaround": round(turn, 2), "Switches": len(slices) - 1})
    b.step("What it means", end)


def _until_done(jobs: list[_Job], key: Callable[[_Job], tuple], why: Callable[[_Job, int], str]) -> list[Slice]:
    """Always take the best one that is there, and let it finish."""
    time, slices, todo = 0, [], list(jobs)
    while todo:
        there = [j for j in todo if j.arrive <= time]
        if not there:
            soon = min(j.arrive for j in todo)
            slices.append((None, time, soon, "Nobody is there yet, so the processor waits."))
            time = soon
            continue
        job = min(there, key=key)
        slices.append((job, time, time + job.burst, why(job, len(there))))
        time += job.burst
        todo.remove(job)
    return slices


@method("First come, first served", r"fcfs(?! disk)(?: scheduling)?|first[- ]come,? first[- ]serve\w*(?: scheduling)?", "scheduling")
def fcfs(b: Board, ask: Ask) -> None:
    jobs = _jobs(ask)
    slices = _until_done(jobs, lambda j: (j.arrive, j.name), lambda j, n: f"{j.name} came first{' of those that wait' if n > 1 else ''}, so it runs until it is finished.")
    _gantt(b, jobs, slices, "Like at a shop counter: whoever comes first is served first, and nobody is interrupted.", "Simple and fair, but one long job makes all short ones behind it wait.")


@method("Shortest job first", r"sjf(?: scheduling| non[- ]?preemptive)*|shortest job (?:first|next)(?: scheduling)?", "scheduling")
def sjf(b: Board, ask: Ask) -> None:
    jobs = _jobs(ask)
    slices = _until_done(jobs, lambda j: (j.burst, j.arrive, j.name), lambda j, n: f"{j.name} needs only {j.burst}, the least of the {n} that wait." if n > 1 else f"Only {j.name} is there, so it may run.")
    _gantt(b, jobs, slices, "Whoever needs the least time goes first. Nobody is interrupted.", "The average waiting time is the smallest possible. But long jobs may wait forever, and nobody knows the times in advance.")


@method("Priority scheduling", r"priority (?:based )?(?:cpu )?scheduling(?: algorithm)?", "scheduling")
def priority(b: Board, ask: Ask) -> None:
    jobs = _jobs(ask)
    slices = _until_done(jobs, lambda j: (j.rank, j.arrive, j.name), lambda j, n: f"{j.name} has the number {j.rank}, the most important of the {n} that wait." if n > 1 else f"Only {j.name} is there, so it may run.")
    _gantt(b, jobs, slices, "Every job has a number for how important it is. Here, 1 is the most important.", "Important jobs are fast. Others can starve, so their number is often improved while they wait. That is called aging.", ranks=True)


@method("Shortest remaining time first", r"srtf(?: scheduling)?|srtn|shortest remaining (?:time|job)(?: first| next)?(?: scheduling)?|preemptive (?:sjf|shortest job first)", "scheduling")
def srtf(b: Board, ask: Ask) -> None:
    jobs = _jobs(ask)
    time, slices, left = 0, [], {j.name: j.burst for j in jobs}
    while any(left.values()):
        there = [j for j in jobs if j.arrive <= time and left[j.name]]
        job = min(there, key=lambda j: (left[j.name], j.arrive, j.name)) if there else None
        why = "Nobody is there yet, so the processor waits." if not job else f"{job.name} has only {left[job.name]} left, the least of all." if len(there) > 1 else f"Only {job.name} is there, so it may run."
        if slices and slices[-1][0] is job:
            slices[-1] = (job, slices[-1][1], time + 1, slices[-1][3])
        else:
            slices.append((job, time, time + 1, why))
        if job:
            left[job.name] -= 1
        time += 1
    _gantt(b, jobs, slices, "Whoever has the least work left goes first. When a shorter job comes, the running one is interrupted.", "It gives the smallest average waiting time of all, but long jobs are interrupted again and again.")


@method("Round robin", r"round[- ]robin(?: scheduling| algorithm)*|rr scheduling", "scheduling")
def round_robin(b: Board, ask: Ask) -> None:
    jobs = _jobs(ask)
    quantum = int(ask.number("quantum|time slice|slice|tq|q", 2, 1, 20))
    time, slices, left = 0, [], {j.name: j.burst for j in jobs}
    coming = sorted(jobs, key=lambda j: (j.arrive, j.name))
    line: list[_Job] = []
    while any(left.values()):
        while coming and coming[0].arrive <= time:
            line.append(coming.pop(0))
        if not line:
            slices.append((None, time, coming[0].arrive, "Nobody is there yet, so the processor waits."))
            time = coming[0].arrive
            continue
        job = line.pop(0)
        run = min(quantum, left[job.name])
        left[job.name] -= run
        time += run
        while coming and coming[0].arrive <= time:
            line.append(coming.pop(0))
        if left[job.name]:
            line.append(job)
            why = f"{job.name} may run for {run}. It still needs {left[job.name]}, so it goes to the end of the line."
        else:
            why = f"{job.name} needs only {run} more, and is finished."
        slices.append((job, time - run, time, why))
    _gantt(b, jobs, slices, f"Everybody gets the processor for {quantum}, then the next one has its turn. The others stand in a line.", "Nobody waits long for the first answer, so a computer feels fast. A very short time slice wastes time with switching.")


def _pages(ask: Ask) -> tuple[list[int], int]:
    text = Ask(ask.text)
    frames = int(ask.number(r"frames?|with|size", 3, 2, 5))
    import re

    early = re.search(r"\b(\d) (?:page )?frames?\b", ask.text)
    frames = int(early[1]) if early and 2 <= int(early[1]) <= 5 else frames
    return [int(v) for v in text.numbers([7, 0, 1, 2, 0, 3, 0, 4, 2, 3, 0, 3, 2], most=16, least=5, low=0, high=99)], frames


def _replace(b: Board, ask: Ask, begin: str, end: str, victim: Callable[[list[int], int, list[int], dict], tuple[int, str]]) -> None:
    """Fill the frames page by page. `victim` says which one has to go, and why."""
    pages, frames = _pages(ask)
    w = min(46, 640 / len(pages))
    table = Table(b, "t", frames + 1, len(pages), y=24, w=w, h=38, head=pages, side=[*(f"frame {i + 1}" for i in range(frames)), ""], side_w=74)
    b.step("Too little room", begin)
    inside: list[int] = []
    memory: dict = {"came": {}, "used": {}, "hand": 0, "bit": {}}
    faults = 0
    for i, page in enumerate(pages):
        hit = page in inside
        if hit:
            say = f"Page {page} is in memory already. That is a hit."
        else:
            faults += 1
            if len(inside) < frames:
                inside.append(page)
                say = f"Page {page} is not there: a page fault. There is a free frame, so it is loaded."
            else:
                at, why = victim(inside, i, pages, memory)
                say = f"Page {page} is not there. {inside[at]} has to go, because {why}."
                inside[at] = page
            memory["came"][page] = i
        memory["used"][page] = i
        memory["bit"][page] = 1
        for r, value in enumerate(inside):
            table.set(r, i, value)
        table.set(frames, i, "hit" if hit else "fault", "done" if hit else "bad")
        table.look((inside.index(page), i), tone="done" if hit else "active")
        b.look(f"th{i}")
        b.step(f"Page {page}: {'hit' if hit else 'fault'}", say, minor=i > 11)
    b.result({"Page faults": faults, "Hits": len(pages) - faults, "Hit rate": f"{(len(pages) - faults) / len(pages) * 100:.0f} %"})
    b.step("The result", end)


@method("FIFO page replacement", r"fifo page(?: replacement)?(?: algorithm)?|first[- ]in,? first[- ]out page replacement|page replacement(?: algorithms?)?|page faults?", "paging")
def page_fifo(b: Board, ask: Ask) -> None:
    def oldest(inside: list[int], i: int, pages: list[int], memory: dict) -> tuple[int, str]:
        at = min(range(len(inside)), key=lambda k: memory["came"][inside[k]])
        return at, "it has been there for the longest time"

    _replace(b, ask, "The numbers on top are the pages a program needs, one after the other. There are only a few frames in memory.", "Easy to build, but it may throw out a page that is used all the time.", oldest)


@method("LRU page replacement", r"lru(?: page(?: replacement)?)?(?: algorithm)?(?! cache)|least recently used(?: page replacement)?(?! cache)", "paging")
def page_lru(b: Board, ask: Ask) -> None:
    def unused(inside: list[int], i: int, pages: list[int], memory: dict) -> tuple[int, str]:
        at = min(range(len(inside)), key=lambda k: memory["used"][inside[k]])
        return at, "it was not used for the longest time"

    _replace(b, ask, "When memory is full, the page that was not used for the longest time has to go.", "What was used just now will probably be needed again. So this comes close to the best possible result.", unused)


@method("Optimal page replacement", r"optimal page(?: replacement)?(?: algorithm)?|belady'?s(?: algorithm| optimal)?", "paging")
def page_optimal(b: Board, ask: Ask) -> None:
    def latest(inside: list[int], i: int, pages: list[int], memory: dict) -> tuple[int, str]:
        def again(page: int) -> int:
            return pages.index(page, i) if page in pages[i:] else 999

        at = max(range(len(inside)), key=lambda k: again(inside[k]))
        return at, "it is never needed again" if again(inside[at]) == 999 else "it is needed later than the others"

    _replace(b, ask, "The page that is needed the latest has to go. For that, one would have to know the future.", "Nothing can be better. No computer can really do it, but it shows how good the others are.", latest)


@method("Second chance (clock)", r"(?:second[- ]chance|clock)(?: page)?(?: replacement)?(?: algorithm)", "paging")
def page_clock(b: Board, ask: Ask) -> None:
    def chance(inside: list[int], i: int, pages: list[int], memory: dict) -> tuple[int, str]:
        while memory["bit"].get(inside[memory["hand"] % len(inside)]):
            memory["bit"][inside[memory["hand"] % len(inside)]] = 0
            memory["hand"] += 1
        at = memory["hand"] % len(inside)
        memory["hand"] += 1
        return at, "it was not used since the hand came by the last time"

    _replace(b, ask, "A hand goes around the frames like in a clock. A page that was used gets a second chance.", "Nearly as good as LRU, but much cheaper: it needs only one bit for each page.", chance)


def _disk(b: Board, ask: Ask, order: Callable[[list[int], int], list[int]], begin: str, end: str) -> None:
    requests = [int(v) for v in ask.numbers([98, 183, 37, 122, 14, 124, 65, 67], most=9, low=0, high=199)]
    head = int(ask.number("head(?: starts?)?(?: position)?|start(?:s|ing)?(?: at)?|from", 53, 0, 199))
    way = order(list(requests), head)

    def x(track: float) -> float:
        return 40 + track / 199 * 680

    b.line("ax", 40, 44, 720, 44, tone="axis")
    for track in (0, 50, 100, 150, 199):
        b.text(f"m{track}", x(track), 20, track, "faint", 12)
    for track in requests:
        b.dot(f"r{track}", x(track), 44, "", "warn", 6)
    down = min(30, 210 / len(way))
    b.dot("head", x(head), 68, "", "active", 8)
    b.text("sum", 720, 290, "moved: 0", "accent", 15, "right")
    b.step("The arm has to move", begin)
    at, total, y = head, 0, 68.0
    for k, track in enumerate(way):
        total += abs(track - at)
        b.line(f"w{k}", x(at), y, x(track), y + down, tone="accent")
        y += down
        b.change("head", x=x(track), y=y)
        wanted = track in requests
        if wanted:
            b.tone("done", f"r{track}")
        b.text("sum", 720, 290, f"moved: {total}", "accent", 15, "right")
        b.step(f"To {track}", f"From {at} to {track}: {abs(track - at)} tracks." if wanted else f"Nothing is wanted here. The arm moves {abs(track - at)} tracks to the {'end' if track in (0, 199) else 'other side'}.")
        at = track
    b.result({"Tracks moved": total, "Per request": round(total / len(requests), 1)})
    b.step("The way of the arm", end)


@method("FCFS disk scheduling", r"fcfs disk(?: scheduling)?|disk scheduling(?: algorithms?)?", "disk")
def disk_fcfs(b: Board, ask: Ask) -> None:
    _disk(b, ask, lambda r, h: r, "The dots are the tracks that programs want to read. Here, they are served in the order in which they came.", "Fair, but the arm runs back and forth.")


@method("SSTF disk scheduling", r"sstf(?: disk)?(?: scheduling)?|shortest seek(?: time)?(?: first)?", "disk")
def disk_sstf(b: Board, ask: Ask) -> None:
    def nearest(left: list[int], at: int) -> list[int]:
        way = []
        while left:
            at = min(left, key=lambda t: (abs(t - at), t))
            left.remove(at)
            way.append(at)
        return way

    _disk(b, ask, nearest, "The arm always goes to the nearest track that is wanted.", "Much shorter ways. But a track at the edge may have to wait for very long.")


def _scan(turn_at_end: bool, back_to_zero: bool) -> Callable[[list[int], int], list[int]]:
    def way(left: list[int], at: int) -> list[int]:
        up = sorted(t for t in left if t >= at)
        low = sorted(t for t in left if t < at)
        ends = [199] if turn_at_end and low and (not up or up[-1] != 199) else []
        if back_to_zero:
            return [*up, *ends, *([0] if turn_at_end and low and low[0] else []), *low]
        return [*up, *ends, *reversed(low)]

    return way


@method("SCAN disk scheduling", r"scan disk(?: scheduling)?|elevator algorithm|scan (?:scheduling|algorithm)", "disk")
def disk_scan(b: Board, ask: Ask) -> None:
    _disk(b, ask, _scan(True, False), "Like an elevator: the arm goes up to the end and takes everything on its way. Then it turns around.", "Nobody waits forever, and the ways are short.")


@method("C-SCAN disk scheduling", r"c[- ]?scan(?: disk)?(?: scheduling| algorithm)*|circular scan", "disk")
def disk_cscan(b: Board, ask: Ask) -> None:
    _disk(b, ask, _scan(True, True), "The arm goes up to the end, jumps back to 0 without reading, and goes up again.", "Everybody waits about equally long, also at the edges.")


@method("LOOK disk scheduling", r"look disk(?: scheduling)?|look (?:scheduling|algorithm)", "disk")
def disk_look(b: Board, ask: Ask) -> None:
    _disk(b, ask, _scan(False, False), "Like an elevator, but the arm turns around at the last wanted track and not at the end of the disk.", "It saves the empty way to the edge.")


@method("Banker's algorithm", r"banker'?s?(?: algorithm)?|deadlock avoidance|safe (?:state|sequence)")
def banker(b: Board, ask: Ask) -> None:
    has = [[0, 1, 0], [2, 0, 0], [3, 0, 2], [2, 1, 1], [0, 0, 2]]
    most = [[7, 5, 3], [3, 2, 2], [9, 0, 2], [2, 2, 2], [4, 3, 3]]
    free = [3, 3, 2]
    need = [[m - h for m, h in zip(ms, hs, strict=True)] for ms, hs in zip(most, has, strict=True)]
    table = Table(b, "t", 5, 3, y=20, w=130, h=34, head=("has", "may want", "still needs"), side=[f"P{i}" for i in range(5)], side_w=60)

    def said(values: list[int]) -> str:
        return "  ".join(map(str, values))

    for r in range(5):
        for c, values in enumerate((has[r], most[r], need[r])):
            table.set(r, c, said(values))
    b.text("free", WIDTH / 2, table.bottom + 34, f"free:  {said(free)}", "accent", 17)
    b.step("A careful bank", "Every process says how much of three things it may want at most. The system only gives something if all can still finish.")
    order: list[str] = []
    while len(order) < 5:
        r = next(i for i in range(5) if f"P{i}" not in order and all(n <= f for n, f in zip(need[i], free, strict=True)))
        for i in range(r):
            if f"P{i}" not in order:
                table.look((i, 2), tone="bad")
        table.look((r, 2))
        before = list(free)
        free = [f + h for f, h in zip(free, has[r], strict=True)]
        order.append(f"P{r}")
        b.text("free", WIDTH / 2, table.bottom + 34, f"free:  {said(free)}", "accent", 17)
        b.step(f"P{r} can finish", f"P{r} needs {said(need[r])}, and {said(before)} is free. It finishes and gives back {said(has[r])}.")
        table.tone("done", (r, 0), (r, 1), (r, 2))
        b.tone("done", f"ts{r}")
    b.result({"Safe order": " ".join(order), "Time": "O(m · n²)"})
    b.step("The state is safe", "All of them can finish in this order. If no such order existed, the system would say no and avoid a deadlock.")


@method("Memory allocation", r"(?:first|best|worst|next)[- ]fit(?:,? (?:and )?(?:first|best|worst|next)[- ]fit)*(?: algorithm| memory allocation| allocation)*|memory allocation(?: strategies)?|fragmentation")
def allocation(b: Board, ask: Ask) -> None:
    blocks = [int(v) for v in ask.numbers([100, 500, 200, 300, 600], name="blocks?|holes?|partitions?", most=7, low=1)]
    wants = [int(v) for v in ask.numbers([212, 417, 112, 426], name="process(?:es)?|requests?|jobs?", most=6, least=2, low=1)]
    ways = [w for w in ("first", "best", "worst") if ask.has(rf"{w}[- ]fit")] or ["first", "best", "worst"]
    unit = (WIDTH - 60 - 8 * (len(blocks) - 1)) / sum(blocks)
    b.text("t", 30, 26, "", "soft", 14, "left")
    result: dict[str, str] = {}
    rules = {"first": "takes the first hole that is big enough", "best": "takes the smallest hole that is big enough", "worst": "takes the biggest hole"}
    for way in ways:
        b.remove("u*", "x*")
        left = list(blocks)
        starts = [30 + sum(blocks[:i]) * unit + 8 * i for i in range(len(blocks))]
        for i, size in enumerate(blocks):
            b.box(f"h{i}", starts[i], 70, size * unit, 70, "", "head")
            b.text(f"s{i}", starts[i] + size * unit / 2, 162, size, "faint", 12)
        b.text("t", 30, 40, f"{way.title()} fit", "accent", 16, "left")
        b.step(f"{way.title()} fit", f"The boxes are free holes in memory. {way.title()} fit {rules[way]}.")
        failed = []
        for k, want in enumerate(wants):
            fits = [i for i, size in enumerate(left) if size >= want]
            if not fits:
                failed.append(want)
                b.look(*(f"h{i}" for i in range(len(blocks))), tone="bad")
                b.step(f"{want} finds no place", f"Together, {sum(left)} is still free, but no single hole has room for {want}. The memory is in pieces.")
                continue
            i = fits[0] if way == "first" else min(fits, key=lambda f: left[f]) if way == "best" else max(fits, key=lambda f: left[f])
            used = blocks[i] - left[i]
            left[i] -= want
            b.box(f"u{k}", starts[i] + used * unit, 70, want * unit, 70, want, "soft")
            b.look(f"u{k}")
            b.step(f"{want} goes into {blocks[i]}", f"{left[i]} is left in this hole.")
        result[f"{way.title()} fit"] = f"{len(wants) - len(failed)} of {len(wants)} placed"
    b.result(result)
    b.step("The result", "The small rests that nobody can use are called fragmentation.")


@method("Paging", r"(?:address translation|(?:demand )?paging(?! file)|page tables?|logical (?:address )?to physical address(?:es)?|virtual (?:address )?to physical address(?:es)?)(?: in os| address translation| hardware)?")
def paging(b: Board, ask: Ask) -> None:
    size = int(ask.number("page size|size", 100, 4, 8192))
    address = int(ask.number("address|logical", 2 * size + size // 3, 0, size * 4 - 1))
    frames = [5, 2, 7, 1]
    page, offset = divmod(address, size)
    b.box("a", 40, 40, 150, 44, address, deep=True)
    b.text("at", 115, 24, "address of the program", "soft", 13)
    table = Table(b, "p", 4, 1, x=270, y=20, w=76, h=36, head=("frame",), side=[f"page {i}" for i in range(4)], side_w=76)
    for i, frame in enumerate(frames):
        table.set(i, 0, frame)
    for i in range(8):
        b.box(f"f{i}", 580, 16 + i * 32, 130, 30, "", "head")
        b.text(f"ft{i}", 570, 36 + i * 32, i, "faint", 12, "right")
    b.text("mt", 645, 290, "memory", "soft", 13)
    b.step("Pages and frames", f"Memory is cut into frames of {size} bytes. A program thinks it has everything for itself, and uses its own addresses.")
    b.box("q", 40, 120, 72, 40, page, "active", deep=True)
    b.box("r", 118, 120, 72, 40, offset, "warn", deep=True)
    b.text("qt", 76, 180, "page", "soft", 13)
    b.text("rt", 154, 180, "rest", "soft", 13)
    b.step("Cut the address", f"{address} : {size} = {page}, and {offset} is left. So it is byte {offset} in page {page}.")
    b.tone("soft", "q")
    table.look((page, 0), tone="done")
    b.line("l1", 194, 140, 266, table.middle(page, 0)[1], tone="accent", arrow=True)
    b.step("Ask the page table", f"The page table says where page {page} really is: in frame {frames[page]}.")
    b.tone("done", f"f{frames[page]}")
    b.line("l2", 426, table.middle(page, 0)[1], 552, 31 + frames[page] * 32, tone="accent", arrow=True)
    real = frames[page] * size + offset
    b.change(f"f{frames[page]}", text=real)
    b.step("The real address", f"{frames[page]} · {size} + {offset} = {real}. There the data is.")
    b.result({"Address": address, "Page": page, "Rest": offset, "In memory": real})
    b.step("Why this trick?", "Programs cannot disturb each other, and the pages of a program may lie anywhere. The processor does this for every access.")


@method("Pipelining", r"(?:(?:instruction|cpu|processor|5[- ]stage|five[- ]stage) pipelin(?:e|ing)|pipelining)(?: in (?:computer architecture|cpu|processors?))?(?: hazards?| stages?)?")
def pipelining(b: Board, ask: Ask) -> None:
    n, stages = int(ask.number("instructions|n", 5, 3, 7)), ["IF", "ID", "EX", "MEM", "WB"]
    tones = ["soft", "warn", "active", "done", "head"]
    total = n + 4
    table = Table(b, "t", n, total, y=26, w=min(62, 620 / total), h=36, head=range(1, total + 1), side=[f"I{i + 1}" for i in range(n)], corner="time →", side_w=70)
    b.step("Like in a factory", "Every instruction goes through five stations: fetch (IF), decode (ID), execute (EX), memory (MEM) and write back (WB).")
    for time in range(total):
        busy = []
        for i in range(n):
            if 0 <= time - i < 5:
                table.set(i, time, stages[time - i], tones[time - i])
                busy.append(f"I{i + 1}")
        b.look(f"th{time}")
        say = "The first instruction is fetched. The other stations have nothing to do yet." if not time else f"{len(busy)} instructions are at work at the same time." if len(busy) > 1 else f"Only {busy[0]} is left."
        b.step(f"Time {time + 1}", say, minor=total > 9 and time > 6)
    b.result({"With a pipeline": f"{total} steps", "Without": f"{n * 5} steps", "Faster": f"{n * 5 / total:.1f} times"})
    b.step("Much faster", "One instruction still takes five steps. But a new one is finished at every step, once the stations are all busy.")


@method("Cache mapping", r"(?:direct[- ]mapped|set[- ]associative|direct)(?: cache)?(?: mapping)?|cache (?:mapping|memory|hits?(?: and miss(?:es)?)?)")
def cache_mapping(b: Board, ask: Ask) -> None:
    lines, wanted = 4, [int(v) for v in ask.numbers([1, 5, 2, 2, 5, 9, 2, 5], most=10, low=0, high=15)]
    row = Row(b, "r", wanted, 26, size=44, numbers=False)
    table = Table(b, "c", lines, 1, x=300, y=100, w=100, h=38, head=("block",), side=[f"line {i}" for i in range(lines)], side_w=70)
    b.step("A small, fast memory", "The numbers are blocks of memory that a program reads. The cache has only four lines, but it is very fast.")
    inside: dict[int, int] = {}
    hits = 0
    for i, block in enumerate(wanted):
        line = block % lines
        hit, old = inside.get(line) == block, inside.get(line)
        hits += hit
        inside[line] = block
        row.tone("done" if hit else "bad", i)
        table.set(line, 0, block)
        table.look((line, 0), tone="done" if hit else "active")
        b.text("calc", 200, 170, f"{block} mod {lines} = {line}", "accent", 15, once=True)
        b.step(f"Block {block}: {'hit' if hit else 'miss'}", f"Block {block} belongs to line {line}. It is there, so the processor does not have to wait." if hit else f"Block {block} belongs to line {line}. It is not there and has to come from the slow memory." + (f" Block {old} is thrown out." if old is not None else ""))
    b.result({"Hits": hits, "Misses": len(wanted) - hits, "Line": "block mod 4"})
    b.step("Direct mapping", "Every block has exactly one place. It is simple and fast, but two blocks with the same place push each other out.")


@method("TCP congestion control", r"(?:tcp )?congestion (?:control|window|avoidance)|slow start|aimd|tcp (?:tahoe|reno)")
def congestion(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 16), (0, 20), names=("rounds", "packets at once"), h=230)
    b.step("How fast may I send?", "Nobody tells the sender how much the network can carry. So it tries carefully, and watches what gets lost.")
    points, window, limit = [(0, 1.0)], 1.0, 16.0
    parts: list[tuple[str, str, list[tuple[float, float]]]] = []
    while window < limit:
        window = min(limit, window * 2)
        points.append((points[-1][0] + 1, window))
    parts.append(("Slow start", "It begins with one packet, and doubles after every round: 1, 2, 4, 8. That is not slow at all.", points))
    more = [points[-1]]
    for _ in range(3):
        more.append((more[-1][0] + 1, more[-1][1] + 1))
    parts.append(("Carefully on", "From 16 on it is careful: only one more in every round.", more))
    lost = more[-1]
    half = lost[1] // 2
    parts.append(("A packet is lost", f"Something got lost at {lost[1]:.0f}. The network is full. The sender goes down to half: {half:.0f}.", [lost, (lost[0] + 1, half)]))
    again = [(lost[0] + 1, half)]
    for _ in range(7):
        again.append((again[-1][0] + 1, again[-1][1] + 1))
    parts.append(("And up again", "From there it grows by one in every round, until the next loss.", again))
    for k, (title, say, way) in enumerate(parts):
        b.path(f"p{k}", [plot.at(*p) for p in way], "bad" if "lost" in title else "active")
        plot.dot("now", *way[-1], f"{way[-1][1]:.0f}")
        b.step(title, say)
        b.tone("accent", f"p{k}")
    b.result({"Up": "+1 each round", "Down": "half", "Name": "AIMD"})
    b.step("Like saw teeth", "Up slowly, down fast. So millions of senders share the internet fairly, without talking to each other.")


@method("Deadlock", r"dead ?locks?(?: in os| example| condition\w*| detection| prevention)*|circular wait")
def deadlock(b: Board, ask: Ask) -> None:
    net = Net(b, r=26, arrows=True)
    net.dot("P1", 160, 130)
    net.dot("P2", 600, 130)
    b.box("R1", 340, 40, 80, 48, "printer", deep=True)
    b.box("R2", 340, 190, 80, 48, "scanner", deep=True)
    b.step("Two programs, two devices", "P1 and P2 both want to print and to scan. Each device can only be used by one at a time.")
    b.line("h1", 340, 70, 190, 118, "has", "done", arrow=True)
    b.tone("soft", "R1")
    b.step("P1 takes the printer", "P1 gets the printer. So far, everything is fine.")
    b.line("h2", 424, 208, 572, 144, "has", "done", arrow=True)
    b.tone("soft", "R2")
    b.step("P2 takes the scanner", "At the same time, P2 gets the scanner.")
    b.line("w1", 184, 146, 336, 212, "wants", "bad", arrow=True)
    b.step("P1 waits", "Now P1 also wants the scanner. It is taken, so P1 waits, and keeps the printer.")
    b.line("w2", 574, 114, 430, 68, "wants", "bad", arrow=True)
    b.step("P2 waits as well", "P2 wants the printer. It waits for P1, and P1 waits for P2.")
    net.tone("bad", "P1", "P2")
    b.step("Nobody can go on", "The arrows form a circle. Both would wait forever. That is a deadlock.")
    b.remove("w2", "h2")
    net.tone("", "P1", "P2")
    b.tone("", "R2")
    b.line("h3", 336, 212, 184, 146, "has", "done", arrow=True)
    b.remove("w1")
    b.tone("soft", "R2")
    net.look("P1", tone="done")
    b.result({"Needed for it": "exclusive use, hold and wait, no taking away, a circle"})
    b.step("The way out", "If all programs take the devices in the same order, a circle can never happen. Then P1 finishes, and P2 comes after it.")


@method("Producer and consumer", r"producer[- ]?(?:and[- ])?consumer(?: problem)?|bounded buffer(?: problem)?|semaphores?")
def producer_consumer(b: Board, ask: Ask) -> None:
    size = int(ask.number("size|buffer|slots", 3, 2, 5))
    b.icon("p", 90, 110, "factory", 64)
    b.text("pt", 90, 166, "producer")
    b.icon("c", 670, 110, "user", 64)
    b.text("ct", 670, 166, "consumer")
    left = WIDTH / 2 - size * 38
    for i in range(size):
        b.box(f"s{i}", left + i * 76, 82, 70, 56, "", "head")
    inside: list[int] = []
    made = 0

    def show(title: str, say: str) -> None:
        for name in [n for n in b.now if n.startswith("v")]:
            if int(name[1:]) not in inside:
                b.remove(name)
        for k, item in enumerate(inside):
            b.box(f"v{item}", left + k * 76 + 8, 92, 54, 36, item, "soft", deep=True)
        b.text("e", WIDTH / 2 - 90, 176, f"free = {size - len(inside)}", "accent", 15)
        b.text("f", WIDTH / 2 + 90, 176, f"full = {len(inside)}", "accent", 15)
        b.step(title, say)

    show("A shelf between two", f"One makes things, the other one uses them. The shelf has room for {size}. Two counters watch it: free and full.")
    for act in ["P"] * size + ["wait", "C", "P"] + ["C"] * size + ["empty"]:
        if act == "P":
            made += 1
            inside.append(made)
            b.look("p")
            show(f"Put in {made}", "The producer puts one more on the shelf. free goes down, full goes up.")
        elif act == "C":
            item = inside.pop(0)
            b.look("c")
            show(f"Take out {item}", "The consumer takes the oldest one. free goes up, full goes down.")
        elif act == "wait":
            b.look("p", tone="bad")
            show("The shelf is full", "free is 0, so the producer has to sleep until somebody takes something.")
        else:
            b.look("c", tone="bad")
            show("The shelf is empty", "full is 0, so now the consumer has to sleep.")
    b.result({"Two counters": "free and full", "A lock": "only one at the shelf"})
    b.step("Nobody runs in circles", "These counters are called semaphores. Whoever cannot go on sleeps, and is woken up in time.")


@dataclass
class _Join:
    title: str
    left: bool
    right: bool
    say: str = field(default="")


@method("SQL joins", r"(?:sql )?(?:(?:inner|left|right|full|outer|cross)(?: outer)? )*joins?(?: in (?:sql|dbms|databases?))?(?: types?)?|types of joins?", "sql")
def joins(b: Board, ask: Ask) -> None:
    people = [(1, "Asha"), (2, "Ravi"), (3, "Meera")]
    marks = [(1, "88"), (3, "93"), (4, "71")]
    first = Table(b, "a", 3, 2, x=30, y=46, w=70, h=32, head=("id", "name"))
    second = Table(b, "m", 3, 2, x=30, y=208, w=70, h=32, head=("id", "marks"))
    b.text("at", 100, 34, "students", "soft", 13)
    b.text("mt", 100, 197, "results", "soft", 13)
    for r in range(3):
        for c in range(2):
            first.set(r, c, str(people[r][c]))
            second.set(r, c, str(marks[r][c]))
    b.step("Two tables", "One table knows the names, the other one the marks. A join puts together what has the same id.")
    kinds = [
        _Join("Inner join", False, False, "Only the ids that are in both tables."),
        _Join("Left join", True, False, "All students. Where there are no marks, the cell stays empty: NULL."),
        _Join("Right join", False, True, "All results. Where no student is known, the name is NULL."),
        _Join("Full join", True, True, "Everything from both tables, with NULL where something is missing."),
    ]
    wanted = [k for k in kinds if ask.has(k.title.split()[0].lower()) or k.title == "Full join" and ask.has("full outer|outer")] or kinds
    b.text("jt", 540, 34, "", "accent", 15)
    for kind in wanted:
        b.remove("r*")
        ids = [i for i in (1, 2, 3, 4) if (i in dict(people) or kind.right) and (i in dict(marks) or kind.left) and (i in dict(people) or i in dict(marks))]
        ids = [i for i in ids if (i in dict(people) and i in dict(marks)) or (i in dict(people) and kind.left) or (i in dict(marks) and kind.right)]
        table = Table(b, "r", len(ids), 3, x=400, y=46, w=94, h=34, head=("id", "name", "marks"))
        b.text("jt", 540, 34, kind.title, "accent", 15)
        for r, i in enumerate(ids):
            name, mark = dict(people).get(i), dict(marks).get(i)
            both = bool(name and mark)
            for c, value in enumerate((str(i), name or "NULL", mark or "NULL")):
                table.set(r, c, value, "done" if both else "" if value != "NULL" else "warn")
        for r in range(3):
            first.look((r, 0), tone="done" if people[r][0] in dict(marks) else "warn" if kind.left else "faint")
            second.look((r, 0), tone="done" if marks[r][0] in dict(people) else "warn" if kind.right else "faint")
        b.step(kind.title, f"{kind.say} That makes {len(ids)} rows.")
    b.step("Which one?", "Think of what you want to keep: only pairs, everything on the left, everything on the right, or all of it.")


@method("Dining philosophers", r"dining philosophers?(?: problem)?")
def philosophers(b: Board, ask: Ask) -> None:
    import math

    cx, cy, n = 380, 160, 5
    seat = [(cx + 215 * math.cos(math.radians(-90 + 72 * i)), cy + 120 * math.sin(math.radians(-90 + 72 * i))) for i in range(n)]
    fork = [(cx + 105 * math.cos(math.radians(-54 + 72 * i)), cy + 62 * math.sin(math.radians(-54 + 72 * i))) for i in range(n)]
    for i in range(n):
        b.dot(f"p{i}", *seat[i], f"P{i + 1}", "", 24)
        b.box(f"f{i}", fork[i][0] - 14, fork[i][1] - 14, 28, 28, "|", deep=True)

    def take(p: int, f: int) -> None:
        (x, y), (a, c) = seat[p], fork[f]
        b.change(f"f{f}", x=a + (x - a) * 0.36 - 14, y=c + (y - c) * 0.36 - 14)
        b.tone("soft", f"f{f}")

    def lay(f: int) -> None:
        b.change(f"f{f}", x=fork[f][0] - 14, y=fork[f][1] - 14)
        b.tone("", f"f{f}")

    b.step("Five thinkers, five forks", "Each one sits between two forks, and needs both of them to eat.")
    for i in range(n):
        take(i, i)
    b.tone("bad", *(f"p{i}" for i in range(n)))
    b.step("All take the left one", "If all take the left fork at the same time, nobody finds a right one. They all wait forever: a deadlock.")
    for i in range(n):
        lay(i)
    b.tone("", *(f"p{i}" for i in range(n)))
    b.step("A simple rule", "Now the last one takes the right fork first. All others take the left one first.")
    for p, forks in ((0, (0, 4)), (2, (2, 1))):
        for f in forks:
            take(p, f)
        b.tone("done", f"p{p}")
    b.step("Two can eat", "P1 and P3 have both forks. The others wait, but not in a circle.")
    for f in (0, 4, 2, 1):
        lay(f)
    b.tone("faint", "p0", "p2")
    for p, forks in ((1, (1, 0)), (3, (3, 2))):
        for f in forks:
            take(p, f)
        b.tone("done", f"p{p}")
    b.step("Then the next ones", "P1 and P3 put their forks down, and P2 and P4 can eat. In the end, everybody gets something.")
    b.step("What it stands for", "The thinkers are programs, and the forks are things they share. One changed rule breaks the circle.")


def _plain(value: float) -> str:
    return number(value)


@method("Amdahl's law", r"amdahl'?s?(?: law)?|speed ?up (?:of|with) parallel\w*")
def amdahl(b: Board, ask: Ask) -> None:
    share = ask.number("parallel|p|percent", 80, 1, 99)
    share = share / 100 if share > 1 else share
    unit = 6.2
    for i, cores in enumerate((1, 2, 4, 8, 16)):
        serial, rest = (1 - share) * 100, share * 100 / cores
        y = 34 + i * 46
        b.text(f"t{i}", 92, y + 21, f"{cores} core{'s' if cores > 1 else ''}", "soft", 13, "right")
        b.box(f"s{i}", 104, y, serial * unit, 32, _plain(round(serial, 1)), "bad")
        b.box(f"p{i}", 104 + serial * unit, y, max(rest * unit, 4), 32, _plain(round(rest, 1)) if rest * unit > 34 else "", "soft")
        speed = 100 / (serial + rest)
        if i:
            b.text(f"x{i}", 104 + (serial + rest) * unit + 12, y + 21, f"{speed:.2f} times faster", "accent", 13, "left")
        b.step(f"{cores} core{'s' if cores > 1 else ''}", f"The job takes 100. Only {_plain(round(share * 100))} % of it can be shared, the red part cannot." if not i else f"The other part shrinks to {_plain(round(rest, 1))}, but the red one stays. {speed:.2f} times faster.")
    b.result({"Limit": f"{1 / (1 - share):.1f} times faster, even with endless cores"})
    b.step("The slow part decides", "However many cores there are: what cannot be shared sets the limit.")
