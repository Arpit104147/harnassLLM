"""The command of the engine trial. Started by hand only, on GitHub's machines or on a person's own computer:

    uv run python -m benchmarks.browser.trial laptop        asks first, then tries the browsers here and deletes them again
    uv run python -m benchmarks.browser.trial run           the same without questions, as the job on GitHub does it
    uv run python -m benchmarks.browser.trial files         downloads every file for every system and prints the checksums
    uv run python -m benchmarks.browser.trial show FOLDER   prints a result for the log and as tables
    uv run python -m benchmarks.browser.trial tables FILE…  the tables of docs/browser/engines.md from one or more results
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import platform
import re
import shutil
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from benchmarks.browser import app_tool, compare, files, processes, questions, report, start, system, ways_out
from benchmarks.browser.book import FILE, Book, block, from_log
from benchmarks.browser.kit import Kit
from benchmarks.browser.react_app import react_app
from benchmarks.browser.server import Site
from benchmarks.browser.steps import PAGES

HERE = Path(__file__).parent
#: Where the browsers lie while the trial runs. In the home folder on purpose: there Ubuntu's rule applies, as it will to the app
FOLDER = Path.home() / "harnass-engine-trial"
_MARK = "made-by-the-engine-trial"
# About what lies on the disk at once: the unpacked browsers and the largest archive, with room to spare
_NEEDED_MB = 1_100
_RESERVE_MB = 500
_LAPTOP_QUESTIONS = "abcdfghi"
#: In this order: first what decides whether the rest can work, then the long comparison, then what stands alone
_ORDER = "dcabfghiek"


# ---------------------------------------------------------------------------------------- the trial


class Trial:
    def __init__(self, said: argparse.Namespace, book: Book) -> None:
        self.said, self.book = said, book
        self.walls = system.Walls(FOLDER, may_ask=said.may_ask)

    async def run(self) -> None:
        self.book.said["system"] = machine(self.said.note)
        self.book.said["asked_for"] = {key: getattr(self.said, key) for key in ("engines", "pages", "questions", "flags")}
        take_folder()
        try:
            programs = await self._fetch()
            if not programs:
                self.book.say("no browser is there, so there is nothing to try")
                return
            with Site(HERE / "pages") as pages, Site(HERE / "probes") as probes:
                kit = Kit(FOLDER, programs, pages, probes, flags=self.said.flags)
                await self._open_the_way(kit)
                for letter in _ORDER:
                    if letter in self.said.questions:
                        await self._question(letter, kit)
                        await asyncio.to_thread(processes.end_all, FOLDER)
        finally:
            await asyncio.to_thread(self._clean_up)
            self.book.save()

    async def _fetch(self) -> dict[str, Path]:
        here = files.this_platform()
        programs: dict[str, Path] = {}
        self.book.said["engines"] = {}
        for name in files.ENGINES:
            build = files.build_of(name, here)
            if name not in self.said.engines:
                continue
            if build is None:
                self.book.said["engines"][name] = {"said": f"its makers offer no program for {here}"}
                continue
            self.book.say(f"fetching the {files.NAMES[name]}")
            got = await self.book.ask(f"fetched.{name}", lambda build=build: asyncio.to_thread(files.get, build, FOLDER), 900)
            if got:
                programs[name], self.book.said["engines"][name] = got
            else:
                self.book.said["engines"][name] = {"said": "it did not come down, see trouble"}
        self.book.said["answers"].pop("fetched", None)
        self.book.save()
        return programs

    async def _open_the_way(self, kit: Kit) -> None:
        """Where Ubuntu's rule is on, no Chromium would start without the profile. Question d loads it itself, as a part of it."""
        if system.rule_is_on() and kit.chromiums() and "d" not in self.said.questions:
            complaint = await asyncio.to_thread(self.walls.load, every_home=True)
            self.book.said["profile"] = complaint or "loaded for the time of the trial"
            if complaint:
                self.book.say(f"AppArmor did not take the rule, so Chromium will probably not start: {complaint}")

    async def _question(self, letter: str, kit: Kit) -> None:
        ask = self.book.ask
        if letter == "a":
            await self._the_actions(kit)
        elif letter == "d":
            await ask("d", lambda: system.sandbox(kit, self.walls), 420)
            if system.rule_is_on() and not self.walls.loaded:  # without it no Chromium starts for the questions after this one
                self.book.said["profile"] = await asyncio.to_thread(self.walls.load, every_home=True) or "loaded at the second try"
        elif letter == "e":
            await ask("e", lambda: asyncio.to_thread(system.libraries, kit), 420)
        elif letter == "k":
            await ask("k", lambda: system.unasked(kit), 560)
        else:
            works: dict[str, tuple[Callable[..., Any], float]] = {
                "b": (questions.start_and_memory, 200), "c": (questions.pipe, 260), "f": (questions.drawing, 160),
                "g": (ways_out.ways_out, 700), "h": (questions.abilities, 420), "i": (questions.hard_end, 150),
            }  # fmt: skip
            work, seconds = works[letter]
            for name in kit.chromiums() if letter == "c" else kit.engines():
                await ask(f"{letter}.{name}", lambda name=name: work(kit, name), seconds)
                await asyncio.to_thread(processes.end_all, FOLDER)

    async def _the_actions(self, kit: Kit) -> None:
        """Question a: the app's own tool on every page, in every run. Then the comparison and the judgement."""
        done: dict[str, list[dict[str, Any]]] = {}
        programs = {run: kit.programs.get(run.split()[0]) for run in app_tool.RUNS}
        async with react_app(f"{kit.pages.address}/app/plain.html") as (address, made_of):
            self.book.said["app_page"] = made_of
            self.book.say(f"the page app is {made_of}")
            places = {"app": address, "sockets": kit.pages.port}
            way = kit.pipe_way or ("" if "c" in self.said.questions else start.PIPE_WAYS[0])
            for run, program in programs.items():
                if program is None or (run.endswith("pipe") and not way):
                    continue
                steps = done[run] = []
                self.book.put(f"a.runs.{run}", {"steps": steps, "trouble": {}})
                for page in self.said.pages:
                    before = len(steps)
                    await self.book.ask(
                        f"a.runs.{run}.trouble.{page}",
                        lambda run=run, program=program, page=page, steps=steps: app_tool.one_page(
                            page, run, program, places, self.book.folder / "pictures", steps.append, way, kit.flags
                        ),
                        260,
                    )
                    self.book.save()
                    await asyncio.to_thread(processes.end_all, FOLDER)
                    self.book.say(f"  {run}, {page}: {len(steps) - before} of {len(PAGES[page].steps)} steps")
        compared = compare.compare(done)
        self.book.put("a.compared", compared)
        self.book.put("judgement", compare.judge(compared))

    def _clean_up(self) -> None:
        processes.end_all(FOLDER)
        if complaint := self.walls.remove():
            self.book.said["trouble"].append(f"the profile could not be taken back: {complaint}. It was never written into the system and is gone after a restart")
        leave_folder()


def machine(note: str) -> dict[str, Any]:
    """The computer, as far as it matters for the numbers. No name of a user or of the computer itself."""
    return {
        "name": os.environ.get("TRIAL_SYSTEM") or platform.platform(terse=True), "platform": files.this_platform(), "version": platform.platform(),
        "image": os.environ.get("ImageVersion", ""), "processor": _processor(), "processors": os.cpu_count(), "memory_mb": _memory_mb(),
        "free_memory_mb": processes.free_memory(), "python": platform.python_version(), "day": datetime.date.today().isoformat(),
        "commit": os.environ.get("GITHUB_SHA", "")[:12], "note": note,
    }  # fmt: skip


def _processor() -> str:
    with suppress(OSError, AttributeError):
        if sys.platform == "darwin":
            return processes.run(["sysctl", "-n", "machdep.cpu.brand_string"]).stdout.strip()
        if sys.platform.startswith("linux") and (found := re.search(r"model name\s*:\s*(.*)", Path("/proc/cpuinfo").read_text())):
            return found[1]
    return platform.processor()


def _memory_mb() -> int:
    with suppress(OSError, ValueError, AttributeError):
        if sys.platform == "win32":
            asked = "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory"
            return int(processes.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", asked]).stdout) // 2**20
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20
    return 0


def take_folder() -> None:
    """Make the folder for the browsers. One that the trial did not make itself is never touched."""
    if FOLDER.exists() and not (FOLDER / _MARK).exists():
        raise SystemExit(f"{FOLDER} is already there and not from this trial. Nothing was done.")
    leave_folder()
    FOLDER.mkdir()
    (FOLDER / _MARK).write_text("The engine trial of harnassLLM made this folder and deletes it at the end.\n", "utf-8")


def leave_folder() -> None:
    if (FOLDER / _MARK).exists():
        for _ in range(3):  # Windows holds on to a program for a moment after it has ended
            shutil.rmtree(FOLDER, ignore_errors=True)
            if not FOLDER.exists():
                break
            (FOLDER / _MARK).touch()


# ---------------------------------------------------------------------------------------- the command


def _listed(known: tuple[str, ...]) -> Callable[[str], list[str]]:
    """Takes `all`, or names with commas between them, in the order of the trial."""

    def read(text: str) -> list[str]:
        asked = [word.strip() for word in text.split(",") if word.strip()]
        if asked in ([], ["all"]):
            return list(known)
        if wrong := [word for word in asked if word not in known]:
            raise argparse.ArgumentTypeError(f"unknown: {', '.join(wrong)}. There are: {', '.join(known)}")
        return [word for word in known if word in asked]

    return read


def command() -> argparse.ArgumentParser:
    asked = argparse.ArgumentParser(prog="python -m benchmarks.browser.trial", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parts = asked.add_subparsers(dest="part", required=True)
    for name in ("run", "laptop"):
        one = parts.add_parser(name)
        one.add_argument("--engines", type=_listed(files.ENGINES), default=list(files.ENGINES))
        one.add_argument("--pages", type=_listed(tuple(PAGES)), default=list(PAGES))
        one.add_argument("--questions", type=_listed(tuple(_ORDER)), default=list(_ORDER if name == "run" else _LAPTOP_QUESTIONS))
        one.add_argument("--flags", type=str.split, default=[], help="more options for Chromium, with spaces between them")
        one.add_argument("--minutes", type=float, default=45.0)
        one.add_argument("--note", default="", help="a word for the report, such as the model that is loaded meanwhile")
        one.add_argument("--out", type=Path, default=Path.home() / "harnass-engine-trial-results")
        one.set_defaults(may_ask=False)
    one = parts.add_parser("files")
    one.add_argument("--out", type=Path, default=Path("engine-trial-files"))
    one = parts.add_parser("show")
    one.add_argument("folder", type=Path)
    one = parts.add_parser("tables")
    one.add_argument("files", type=Path, nargs="*", help="results.json of each system, or a log of GitHub that holds one")
    return asked


def ask_first(said: argparse.Namespace) -> bool:
    """Tell a person what will happen on their computer, and begin only after a yes."""
    free = shutil.disk_usage(Path.home()).free // 10**6
    fetched = [files.NAMES[name] for name in said.engines if files.build_of(name, files.this_platform())]
    print(
        f"This tries {', '.join(fetched)} on this computer.\n"
        f"- It downloads them from Google and from GitHub, about 430 MB, into {FOLDER}.\n"
        f"- It needs about {_NEEDED_MB / 1000:.1f} GB on the disk while it runs. {free / 1000:.1f} GB are free now.\n"
        "- It deletes the browsers at the end. Only the result stays, a few MB at most.\n"
        f"- The result goes to {said.out}. Nothing is sent anywhere.\n"
        f"- It takes up to {said.minutes:.0f} minutes. Your own browser and its data are not touched."
    )
    if free < _NEEDED_MB + _RESERVE_MB:
        print("\nThat is too little room on the disk, so nothing was done.")
        return False
    if system.rule_is_on():
        print(
            "\nThis Ubuntu lets only programs that it knows build walls around web pages. So that Chromium starts here with its walls,\n"
            f"the trial loads one AppArmor rule for the browsers in {FOLDER} and removes it at the end.\n"
            "For that sudo asks for your password. If you leave it empty, only Lightpanda can be tried."
        )
        said.may_ask = True
    try:
        return input("\nBegin? Type yes: ").strip().lower() in ("yes", "y")
    except EOFError:  # nobody is there who could say yes
        return False


def hash_all(folder: Path) -> int:
    """Question j. Saves after each file, so that one that does not come down costs nothing but itself."""
    book = Book(folder, minutes=60)

    def done(found: dict[str, Any]) -> None:
        book.said = found
        book.save()
        book.say(f"{len(found['files'])} files, {len(found['errors'])} errors")

    done(files.look_at_all(on_done=done))
    return 1 if book.said["errors"] else 0


def show(folder: Path) -> None:
    """Print the result for the log, and the tables for GitHub's summary."""
    place = folder / FILE
    if not place.is_file():
        print(f"There is no result in {folder}.")
        return
    said = json.loads(place.read_text("utf-8"))
    print(block(said))
    text = report.files_document(said) if "files" in said else report.document({said.get("system", {}).get("name", "here"): said})
    (folder / "summary.md").write_text(text, "utf-8")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(text[:900_000])


def tables(places: list[Path]) -> str:
    """The tables from the results of several systems. Without any, the empty ones."""
    results, packs = {}, ""
    for place in places:
        text = place.read_text("utf-8", "replace")
        said = json.loads(text) if text.lstrip().startswith("{") else from_log(text)
        if "files" in said:
            packs = report.files_document(said)
        else:
            results[said["system"]["name"]] = said
    return report.document(results) + "\n" + (packs or report.files_document({}))


def main(words: list[str] | None = None) -> int:
    said = command().parse_args(words)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]  a console of Windows may know few letters
    if said.part == "show":
        show(said.folder)
    elif said.part == "tables":
        print(tables(said.files))
    elif said.part == "files":
        return hash_all(said.out)
    elif said.part == "run" or ask_first(said):
        book = Book(said.out, minutes=said.minutes)
        asyncio.run(Trial(said, book).run())
        if said.part == "laptop":
            print(f"\n{report.document({'this computer': book.said})}\nDone. The browsers are deleted. The result is in {said.out / FILE}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
