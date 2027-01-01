"""Turns the results of one or several systems into the tables for people: GitHub's summary and docs/browser/engines.md."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from benchmarks.browser.app_tool import RUNS
from benchmarks.browser.compare import AGAIN, YARDSTICK
from benchmarks.browser.files import NAMES
from benchmarks.browser.steps import PAGES, TOPICS
from harnass.engine.tool_schemas import BROWSER_ACTIONS

SYSTEMS = ("ubuntu-22.04", "ubuntu-24.04", "windows-latest", "macos-latest")
NOT_YET = "not run yet"
Results = dict[str, dict[str, Any]]


def _dig(said: Any, *way: str) -> Any:
    for name in way:
        said = said.get(name) if isinstance(said, dict) else None
    return said


def _cell(value: Any) -> str:
    """One value as a person reads it in a narrow cell."""
    if value is None:
        return "no answer"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        return f"error: {value['error']}"[:160] if "error" in value else ", ".join(f"{k}: {_cell(v)}" for k, v in value.items())[:300]
    if isinstance(value, list | tuple):
        return ", ".join(map(str, value))[:300] or "none"
    return str(value)[:300]


def _table(head: Iterable[str], rows: Iterable[Iterable[Any]]) -> str:
    def line(cells: Iterable[Any]) -> str:
        return "| " + " | ".join(str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells) + " |"

    top = list(head)
    return "\n".join([line(top), "|" + "---|" * len(top), *map(line, rows)])


def _across(results: Results, *way: str, show: Callable[[Any], str] = _cell) -> list[str]:
    """One fact for every system, in a cell each."""

    def cell(system: str) -> str:
        if system not in results:
            return NOT_YET
        found = _dig(results[system], "answers", *way)
        return show(found) if found is not None or _dig(results[system], "answers", way[0]) is not None else "not asked"

    return [cell(system) for system in _systems(results)]


def _systems(results: Results) -> list[str]:
    """The systems of the table: the four of the trial when nothing ran yet, or else those that ran."""
    return [*results] if results else list(SYSTEMS)


def document(results: Results) -> str:
    """All tables. Without any result they have the same rows and say that nothing ran yet."""
    parts = [_judgement(results), _actions(results), _differences(results), _start_and_memory(results), _pipe(results), _walls(results),
             _libraries(results), _drawing(results), _gate(results), _abilities(results), _ends(results), _unasked(results), _machines(results)]  # fmt: skip
    return "\n\n".join(part for part in parts if part) + "\n"


def _engines(results: Results) -> list[str]:
    return list(NAMES)


def _judgement(results: Results) -> str:
    yes = {True: "yes", False: "no"}
    rows = [["**Go on with Lightpanda**", *_across(results, "judgement", "go_on", show=lambda said: yes.get(said, "undecided"))], ["Why", *_across(results, "judgement", "why")]]
    for topic in TOPICS:
        rows.append([f"{topic}: steps the same", *_across(results, "judgement", "topics", topic, "steps")])
    rows.append(["reports success and did nothing", *_across(results, "judgement", "wrong_without_an_error")])
    return "### The judgement\n\n" + _table(["Lightpanda against the full Chrome", *_systems(results)], rows)


def _actions(results: Results) -> str:
    """One word for each action, engine and system. Systems that say the same share it."""
    runs = [run for run in RUNS if run not in (YARDSTICK, AGAIN)]
    rows = []
    for action in BROWSER_ACTIONS:
        cells = []
        for run in runs:
            words = dict(zip(_systems(results), _across(results, "a", "compared", "actions", action, run), strict=True))
            words = {system: "not there" if word == "no answer" and run == "lightpanda" and "windows" in system else word for system, word in words.items()}
            for system, said in results.items():
                if words[system] == "same" and run in (_dig(said, "answers", "a", "compared", "other_sizes", action) or []):
                    words[system] = "same, other sizes"
            kinds = set(words.values())
            cells.append(kinds.pop() if len(kinds) == 1 else ", ".join(f"{system}: {word}" for system, word in words.items()))
        rows.append([action, *cells])
    return "### a. The 25 actions\n\nAgainst the full Chrome, started as the app starts it today.\n\n" + _table(["Action", *(RUNS[run] for run in runs)], rows)


def _differences(results: Results) -> str:
    """The steps that were not the same, with the first line that differs. Only where something ran."""
    lines = []
    for system, said in results.items():
        runs = _dig(said, "answers", "a", "runs") or {}
        base = {(step["page"], step["number"]): step for step in runs.get(YARDSTICK, {}).get("steps", [])}
        failed = _dig(said, "answers", "a", "compared", "yardstick_failed") or []
        lines += [f"- {system}: the full Chrome itself failed the proof of {line}" for line in failed]
        for run, judged in (_dig(said, "answers", "a", "compared", "steps") or {}).items():
            done = {(step["page"], step["number"]): step for step in runs.get(run, {}).get("steps", [])}
            for step in judged:
                place = step["page"], step["number"]
                if step["verdict"] != "same":
                    ours, theirs = _first_difference(done.get(place, {}), base.get(place, {}))
                    steady = "" if step["steady"] else ", and not steady in Chrome itself"
                    lines.append(f"- {system}, {run}, {place[0]} {place[1]} `{step['action']}`: {step['verdict']}{steady}. It said `{ours}`, Chrome `{theirs}`")
    return "<details><summary>Every step that was not the same</summary>\n\n" + "\n".join(lines[:200]) + "\n\n</details>" if lines else ""


def _first_difference(step: dict[str, Any], base: dict[str, Any]) -> tuple[str, str]:
    if step.get("proof", True) != base.get("proof", True):
        return f"proof: {step.get('proof')}"[:160].replace("`", "'"), f"proof: {base.get('proof')}"[:160]
    ours, theirs = str(step.get("text", "nothing, the step was not reached")).splitlines(), str(base.get("text", "")).splitlines()
    for number in range(max(len(ours), len(theirs))):
        one, other = (lines[number] if number < len(lines) else "(nothing)" for lines in (ours, theirs))
        if one != other:
            return one[:160].replace("`", "'"), other[:160].replace("`", "'")
    return "the same", "the same"


def _start_and_memory(results: Results) -> str:
    rows = []
    for name in _engines(results):
        for title, key in (("first start, s", "first_start_s"), ("later starts, s", "next_start_s")):
            rows.append([f"{NAMES[name]}: {title}", *_across(results, "b", name, key)])
        for title in ("no page", "one page", "two pages", "a long table", "a WebGL scene"):
            rows.append([f"{NAMES[name]}: {title}, MB", *_across(results, "b", name, "memory", title, "mb")])
    kinds = [[system, _cell(_dig(said, "answers", "b", "full", "memory", "no page", "kind"))] for system, said in results.items()]
    return "### b. Start time and memory\n\n" + _table(["Engine", *_systems(results)], rows) + "\n\nKind of number: " + (
        "; ".join(f"{system}: {kind}" for system, kind in kinds) or NOT_YET
    )


def _pipe(results: Results) -> str:
    rows = []
    for name in ("full", "shell"):
        rows.append([f"{NAMES[name]}: works over a pipe", *_across(results, "c", name, "works")])
        rows.append([f"{NAMES[name]}: each way", *_across(results, "c", name, "ways", show=_ways)])
        rows.append([f"{NAMES[name]}: open ports with the pipe", *_across(results, "c", name, "ways", show=_ports)])
    return "### c. The pipe\n\n" + _table(["Engine", *_systems(results)], rows)


def _ways(ways: Any) -> str:
    return ", ".join(f"{way}: {'yes' if facts.get('works') else facts.get('reason', 'no')[:200]}" for way, facts in (ways or {}).items()) or "no answer"


def _ports(ways: Any) -> str:
    return _cell(sorted({port for facts in (ways or {}).values() for port in facts.get("open_ports", [])})) if ways else "no answer"


def _walls(results: Results) -> str:
    rows = [["Ubuntu's rule against walls is on", *_across(results, "d", "ubuntus_rule")]]
    for title, key in (("as the machine is", "as_the_machine_is"), ("with a profile for this folder", "profile_for_this_folder"), ("with a profile for every home folder", "profile_for_every_home")):
        for name in ("full", "shell"):
            rows.append([f"{NAMES[name]}, {title}: starts", *_across(results, "d", key, name, "starts")])
            rows.append([f"{NAMES[name]}, {title}: walls hold", *_across(results, "d", key, name, "walls_hold")])
    return "### d. The sandbox\n\n" + _table(["Started without `--no-sandbox`", *_systems(results)], rows)


def _libraries(results: Results) -> str:
    rows = []
    for name in _engines(results):
        for title, key in (("wants", "wanted"), ("missing on the machine", "missing_here"), ("missing in a bare Ubuntu", "missing_in_a_bare_system")):
            rows.append([f"{NAMES[name]}: {title}", *_across(results, "e", name, key)])
    rows.append(["Only the full one wants", *_across(results, "e", "only_the_full_one_wants")])
    return "### e. Libraries of the system\n\n" + _table(["Engine", *_systems(results)], rows)


def _drawing(results: Results) -> str:
    rows = []
    for name in _engines(results):
        for who in ("software", "graphics card"):
            if name == "lightpanda" and who != "software":
                continue
            rows.append([f"{NAMES[name]}, {who}: WebGL2", *_across(results, "f", name, who, "renderer", "webgl2")])
            rows.append([f"{NAMES[name]}, {who}: canvas game, frames in 3 s", *_across(results, "f", name, who, "canvas_game", "frames")])
            rows.append([f"{NAMES[name]}, {who}: WebGL scene, frames in 3 s", *_across(results, "f", name, who, "webgl_scene", "frames")])
    return "### f. Canvas and WebGL\n\n" + _table(["Engine", *_systems(results)], rows)


def _gate(results: Results) -> str:
    rows = []
    for name in _engines(results):
        label = NAMES[name]
        rows.append([f"{label}: nothing went round the gate", *_across(results, "g", name, "through_one_gate", "nothing_went_round")])
        rows.append([f"{label}: what came where", *_across(results, "g", name, "through_one_gate", "ways", show=_by_place)])
        rows.append([f"{label}: password in the proxy's address", *_across(results, "g", name, "password_in_the_address", "works")])
        if name != "lightpanda":
            rows.append([f"{label}: two spaces, two gates", *_across(results, "g", name, "two_spaces_two_gates", "each_uses_its_own")])
            rows.append([f"{label}: gate with a password, what came where", *_across(results, "g", name, "gate_that_asks_for_a_password", "ways", show=_by_place)])
            rows.append([f"{label}: what keeps a video call inside", *_across(results, "g", name, "video_call", show=_kept_inside)])
    return "### g. The gate\n\n" + _table(["Engine", *_systems(results)], rows)


def _by_place(ways: Any) -> str:
    places: dict[str, list[str]] = {}
    for way, facts in (ways or {}).items():
        if "came" in facts:
            worked = "" if facts["page_saw"].startswith("ok") else " (page failed)"
            places.setdefault(facts["came"], []).append(way + worked)
    return "; ".join(f"{place}: {', '.join(found)}" for place, found in sorted(places.items())) or "no answer"


def _kept_inside(tries: Any) -> str:
    return ", ".join(f"{title}: {_cell(facts.get('kept_inside', facts))}" for title, facts in tries.items()) if isinstance(tries, dict) and "error" not in tries else _cell(tries)


def _abilities(results: Results) -> str:
    titles = {
        "isolated_world": "isolated world", "accessibility_tree": "tree for screen readers", "screencast": "live picture", "file_input": "file into a form",
        "downloads_for_each_space": "downloads for each space", "place_of_an_error": "place of an error, with its map",
        "pause_a_script": "stop an endless loop", "answer_a_dialog": "answer a dialog", "close_a_space": "two closed-off spaces",
    }  # fmt: skip
    rows = [[f"{NAMES[name]}: {title}", *_across(results, "h", name, key, "works")] for name in _engines(results) for key, title in titles.items()]
    rows += [[f"{NAMES[name]}: pictures each second, KB each", *_across(results, "h", name, "screencast", show=_screencast)] for name in ("full", "shell")]
    return "### h. Single abilities\n\n" + _table(["Engine", *_systems(results)], rows)


def _screencast(facts: Any) -> str:
    return f"{facts['pictures_each_second']}, {facts['kb_each']}" if isinstance(facts, dict) and "kb_each" in facts else "none"


def _ends(results: Results) -> str:
    rows = []
    for name in _engines(results):
        for title, key in (("main process ended hard", "main_process_ended_hard"), ("connection closed", "connection_closed")):
            rows.append([f"{NAMES[name]}: left 10 s after: {title}", *_across(results, "i", name, key, "left_after_10_s")])
    return "### i. The hard end\n\n" + _table(["Engine", *_systems(results)], rows)


def _unasked(results: Results) -> str:
    titles = {case: None for said in results.values() for case in (_dig(said, "answers", "k") or {}) if isinstance(_dig(said, "answers", "k", case), dict)}
    rows = [[case, *_across(results, "k", case, show=_by_itself)] for case in titles or ["lightpanda as it is shipped", "lightpanda without usage reports"]]
    return "### k. Connections that nobody asked for\n\n" + _table(["Names and addresses that it asked for by itself", *_systems(results)], rows)


def _by_itself(facts: Any) -> str:
    if not isinstance(facts, dict) or "error" in facts:
        return _cell(facts)
    return _cell(facts.get("names_by_itself", facts.get("connections_elsewhere")))


def _machines(results: Results) -> str:
    rows = [[key.replace("_", " "), *(NOT_YET if system not in results else _cell(_dig(results[system], "system", key)) for system in _systems(results))]
            for key in ("name", "processor", "processors", "memory_mb", "free_memory_mb", "day", "note")]  # fmt: skip
    rows.append(["the page `app`", *(NOT_YET if system not in results else _cell(_dig(results[system], "app_page")) for system in _systems(results))])
    rows.append(["trouble", *(NOT_YET if system not in results else _cell(_dig(results[system], "trouble")) for system in _systems(results))])
    return "### The machines\n\n" + _table(["", *_systems(results)], rows)


def files_document(found: dict[str, Any]) -> str:
    """Question j: every file with its size and checksum, and how the archives are built."""
    rows = []
    for name, facts in found.get("files", {}).items():
        pack = facts.get("zip", {})
        rows.append([
            name, facts["platform"], f"{facts['size'] / 1e6:.0f}", f"{pack['unpacked_bytes'] / 1e6:.0f}" if pack else "the same", f"`{facts['sha256']}`",
            _cell(facts["same_as_the_servers_checksum"]), _cell(pack.get("top")) if pack else "one program", len(pack.get("links", {})), len(pack.get("may_run", [])),
        ])  # fmt: skip
    head = ["File", "For", "MB", "MB unpacked", "SHA-256", "Same as the server's checksum", "Folders at the top", "Links", "Files that may run"]
    trouble = "".join(f"\n- {line}" for line in found.get("errors", []))
    return "### j. The files\n\n" + _table(head, rows) + (f"\n\nTrouble:{trouble}" if trouble else "") + "\n"


def pages_text() -> str:
    return ", ".join(f"`{name}` ({page.title})" for name, page in PAGES.items())
