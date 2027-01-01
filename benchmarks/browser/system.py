"""The questions about the system: Ubuntu's rule against walls (d), missing libraries (e), and connections nobody asked for (k)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from benchmarks.browser import processes, start
from benchmarks.browser.kit import Kit, show
from benchmarks.browser.lonely import NAME_FILES

REPO = Path(__file__).parent.parent.parent
_RULE = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
_PROFILE_NAME = "harnass-engine-trial"


# ---------------------------------------------------------------------------------------- d: the walls


def rule_is_on() -> bool | None:
    """Whether Ubuntu stops programs that it does not know from building walls. None where there is no such rule."""
    with suppress(OSError, ValueError):
        return bool(int(_RULE.read_text()))
    return None


def profile_text(folder: Path, *, every_home: bool) -> str:
    """One AppArmor profile for exactly the browsers in this folder, after the example in Chromium's own documents.

    `unconfined` takes nothing away from the program, and `userns` gives the one right it lacks. With `every_home` the folder
    is named as it lies in the home folder of any user, which is how a package for everybody has to say it.
    """
    place = str(folder)
    if every_home and folder.is_relative_to(Path.home()):
        place = "@{HOME}/" + folder.relative_to(Path.home()).as_posix()
    return (
        "abi <abi/4.0>,\ninclude <tunables/global>\n\n"
        f'profile {_PROFILE_NAME} "{place}/**/chrome{{,-headless-shell}}" flags=(unconfined) {{\n  userns,\n}}\n'
    )


class Walls:
    """Lets the browsers of the trial's folder build their walls on newer Ubuntu, and takes that right back at the end."""

    def __init__(self, folder: Path, *, may_ask: bool = False) -> None:
        self.folder, self.may_ask = folder, may_ask
        self.loaded = ""
        self.text = ""

    def _parser(self, option: str, text: str) -> str:
        """Call AppArmor's own program. Returns what it complains about. On a person's computer sudo may ask for the password."""
        command = ["sudo", *([] if self.may_ask else ["-n"]), "apparmor_parser", option]
        with tempfile.NamedTemporaryFile("w", prefix="et-", suffix=".apparmor", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            try:
                said = subprocess.run([*command, file.name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", timeout=120, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return f"{type(exc).__name__}: {exc}"
        return "" if said.returncode == 0 else said.stdout.strip() or f"it ended with {said.returncode}"

    def load(self, *, every_home: bool) -> str:
        """Load the profile. An older AppArmor does not know the line about its version, so without it once more."""
        text = profile_text(self.folder, every_home=every_home)
        complaint = self._parser("-r", text)
        if complaint and "abi" in complaint:
            text = text.partition("\n")[2]
            complaint = self._parser("-r", text)
        if not complaint:
            self.loaded, self.text = "every home" if every_home else "this folder", text
        return complaint

    def remove(self) -> str:
        if not self.loaded:
            return ""
        complaint = self._parser("-R", self.text)
        if not complaint:
            self.loaded = ""
        return complaint


async def sandbox(kit: Kit, walls: Walls) -> dict[str, Any]:
    """Does each Chromium start from a folder in the home folder with its walls, before and after one profile for that folder?"""
    found: dict[str, Any] = {
        "ubuntus_rule": "there is no such rule here" if rule_is_on() is None else rule_is_on(), "folder": "in the home folder" if kit.folder.is_relative_to(Path.home()) else str(kit.folder),
        "as_the_machine_is": {name: await _starts(kit, name) for name in kit.chromiums()},
    }  # fmt: skip
    if rule_is_on():
        for title, every_home in (("profile_for_this_folder", False), ("profile_for_every_home", True)):
            complaint = await asyncio.to_thread(walls.load, every_home=every_home)
            found[title] = {"text": profile_text(Path("~/harnass-engine-trial"), every_home=False) if not every_home else walls.text, "complaint": complaint}
            if not complaint:
                found[title] |= {name: await _starts(kit, name) for name in kit.chromiums()}
    return found


async def _starts(kit: Kit, name: str) -> dict[str, Any]:
    """Start it once over a port, as the app does today, and look at the walls of the process that holds the page."""
    try:
        async with asyncio.timeout(90), kit.started(name, way="port") as engine:
            await show(await engine.tab(), f"{kit.pages.address}/text.html")
            listed = await asyncio.to_thread(processes.of_folder, kit.folder)
            pages = [process for process in listed if process.kind == "renderer"]
            walls = await asyncio.to_thread(lambda: [processes.walls(process) for process in pages])
            good = [wall.get("seccomp") == 2 and wall.get("own_rooms", {}).get("user") is True for wall in walls]
            return {
                "starts": True, "ready_s": round(engine.ready, 2), "walls_hold": all(good) if good and processes._LINUX else None,
                "page_processes": walls, "no_sandbox_option": any("--no-sandbox" in process.command for process in listed),
            }  # fmt: skip
    except Exception as exc:  # whatever it is: the other engine and the profile have to get their turn
        return {"starts": False, "said": f"{type(exc).__name__}: {exc}"[-1500:]}


# ---------------------------------------------------------------------------------------- e: missing libraries


def libraries(kit: Kit) -> dict[str, Any]:
    """Which libraries of the system each browser wants, which are missing here, and which are missing in a bare system."""
    if not processes._LINUX:
        return {"said": "only Linux leaves these to the system"}
    found: dict[str, Any] = {}
    for name, program in kit.programs.items():
        said = processes.run(["ldd", str(program)])
        lines = (said.stdout + said.stderr).splitlines()
        wanted = {line.split()[0]: (line.split("=>")[1].split("(")[0].strip()) for line in lines if "=>" in line}
        found[name] = {
            "wanted": len(wanted), "missing_here": [library for library, place in wanted.items() if place == "not found"],
            "packages": _packages([place for place in wanted.values() if place.startswith("/")]), "libraries": sorted(wanted),
        }  # fmt: skip
        if not wanted:
            found[name]["said"] = " ".join(lines)[:200]
        found[name] |= _in_a_bare_system(program)
    if {"full", "shell"} <= found.keys():
        found["only_the_full_one_wants"] = sorted(set(found["full"]["libraries"]) - set(found["shell"]["libraries"]))
        found["only_the_shell_wants"] = sorted(set(found["shell"]["libraries"]) - set(found["full"]["libraries"]))
    return found


def _packages(places: list[str]) -> list[str]:
    """The packages of Debian or Ubuntu that these libraries belong to."""
    if not shutil.which("dpkg"):
        return []
    found = set()
    for place in places:
        real = os.path.realpath(place)
        for path in dict.fromkeys((place, real, real.removeprefix("/usr"), f"/usr{place}")):
            said = processes.run(["dpkg", "-S", path])
            if said.returncode == 0:
                found.add(said.stdout.split(":")[0])
                break
    return sorted(found)


def _in_a_bare_system(program: Path) -> dict[str, Any]:
    """The same question in an empty Ubuntu of the same version, where no other program has brought libraries along."""
    version = re.search(r'VERSION_ID="([\d.]+)"', Path("/etc/os-release").read_text("utf-8"))
    if not shutil.which("docker") or not version:
        return {"missing_in_a_bare_system": "not tried: there is no Docker here"}
    image = f"ubuntu:{version[1]}"
    try:
        said = processes.run(["docker", "run", "--rm", "--network", "none", "-v", f"{program.parent}:/b:ro", image, "ldd", f"/b/{program.name}"], seconds=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"missing_in_a_bare_system": f"not tried: {exc}"}
    if "=>" not in said.stdout and "statically" not in said.stdout + said.stderr:
        return {"missing_in_a_bare_system": f"not tried: {(said.stderr or said.stdout).strip()[-300:]}"}
    return {"missing_in_a_bare_system": sorted({line.split()[0] for line in said.stdout.splitlines() if "not found" in line}), "bare_system": image}


# ---------------------------------------------------------------------------------------- k: what nobody asked for


def lonely_cases(kit: Kit) -> dict[str, list[str]]:
    """The starts that are watched in a network that leads nowhere. The first shows that the method sees such connections."""
    cases = {}
    if "lightpanda" in kit.programs:
        cases |= {
            "lightpanda as it is shipped": ["lightpanda", "--telemetry"], "lightpanda without usage reports": ["lightpanda"],
            "lightpanda without usage reports, behind a gate": ["lightpanda", "--gate"],
        }  # fmt: skip
    for name in kit.chromiums():
        cases[f"{name} behind a gate, allowed to look up names"] = [name, "--gate"]
    return cases


async def unasked(kit: Kit) -> dict[str, Any]:
    """What each engine asks of the network by itself. On Linux in a closed network with a name server that writes down every name."""
    if not processes._LINUX:
        if "lightpanda" in kit.programs:
            return {"lightpanda without usage reports": await _watched(kit)}
        return {"said": "only Linux can close a program into a network of its own"}
    found: dict[str, Any] = {}
    for title, (name, *options) in lonely_cases(kit).items():
        command = [name, str(kit.programs[name]), *options, *(f"--flag={flag}" for flag in kit.flags)]
        if kit.pipe_way:
            command.append(f"--way={kit.pipe_way}")
        try:
            found[title] = await asyncio.to_thread(_alone, command)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            found[title] = {"error": f"{type(exc).__name__}: {exc}"[:800]}
        await asyncio.to_thread(processes.end_all, kit.folder)
    return found


def _alone(command: list[str]) -> dict[str, Any]:
    """Run a program in a network of its own, in which only this computer exists and every name leads to it."""
    paths = os.pathsep.join([str(REPO), *(path for path in sys.path if path)])
    with _name_files() as names:
        said = processes.run(
            [
                "sudo", "-n", "unshare", "--net", "--mount", "env", f"PATH={os.environ['PATH']}", f"PYTHONPATH={paths}",
                sys.executable, "-m", "benchmarks.browser.lonely", "--close-in", str(os.getuid()), str(os.getgid()), str(Path.home()), names, *command,
            ],
            seconds=90,
        )  # fmt: skip
    marked = re.search(r"^FOUND (.*)$", said.stdout, re.M)
    if not marked:
        raise ValueError(f"it ended with {said.returncode}: {(said.stderr or said.stdout).strip()[-700:]}")
    return json.loads(marked[1])


@contextmanager
def _name_files() -> Iterator[str]:
    with tempfile.TemporaryDirectory(prefix="et-") as folder:
        os.chmod(folder, 0o755)
        for name, text in NAME_FILES.items():
            (Path(folder) / name).write_text(text, "utf-8")
            (Path(folder) / name).chmod(0o644)
        yield folder


async def _watched(kit: Kit) -> dict[str, Any]:
    """macOS: no closed network, so the open connections are looked at many times. A short one can be missed."""
    seen: set[str] = set()
    async with start.lightpanda(kit.programs["lightpanda"]) as engine:
        tab = await engine.tab()
        shown = asyncio.ensure_future(show(tab, f"{kit.pages.address}/text.html"))
        for _ in range(40):
            seen |= set(await asyncio.to_thread(lambda: processes.connections(processes.of_folder(kit.folder))))
            await asyncio.sleep(0.25)
        await shown
    outside = sorted(line for line in seen if "127.0.0.1" not in line and "[::1]" not in line)
    return {"method": "the open connections, looked at four times a second for ten seconds", "connections_elsewhere": outside, "all_seen": sorted(seen)[:20]}
