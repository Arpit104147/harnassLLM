"""Has an installed app get its own browser and look at a page with it, like a person whose computer has no browser.

    python installer/check_browser.py /usr/lib/harnassLLM/backend/harnassllm

The program is the backend of the installed app. All goes through the app itself: its routes get the browser, and a
stand-in for the model uses the tool `browser`. It needs the internet for the download. Where the app names a command that
helps, that command is run, as a person would do.
"""

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from check_backend import asker, results_of, serve_model, started, surroundings
from get_browser import get
from harnass.runtime.browser_builds import read_pins

MINUTES = 10  # for the download and the first start, on a slow day
PAGE = """<!doctype html><meta charset="utf-8"><title>Tea</title><link rel="icon" href="data:,">
<h1>Tea</h1><canvas id="cup" width="300" height="200"></canvas><button id="pour">Pour</button><p id="said">Empty.</p>
<script>
  const pen = document.getElementById("cup").getContext("2d");
  document.getElementById("pour").onclick = (event) => {
    pen.fillStyle = "#a52"; pen.fillRect(40, 40, 160, 120);
    document.getElementById("said").textContent = event.isTrusted ? "The cup is full." : "Nobody pressed it.";
  };
</script>"""
STEPS: list[tuple[str, dict[str, Any]]] = [
    ("browser", {"action": "open", "url": "index.html"}),
    ("browser", {"action": "click", "target": "#pour"}),
    ("browser", {"action": "assert", "code": "document.getElementById('said').textContent === 'The cup is full.'"}),
    ("browser", {"action": "screenshot"}),
]


# ---------------------------------------------------------------- the app's routes about its own browser, in server/routes_browser.py


def state_of(ask: Callable[..., str]) -> dict[str, Any]:
    """What the settings show. Used here: `source` ("" for no browser, "own" for the app's), `program`, `busy`, and of
    `build` the fields `version`, `newest`, `size`, `received`, `error` and `command`."""
    return json.loads(ask("/browser"))


def begin_to_get(ask: Callable[..., str]) -> None:
    """A click on "Get the app's browser". It goes on in the background, and `state_of` says how far it is."""
    ask("/browser/download", method="POST")


# ---------------------------------------------------------------- what a person would do


def get_the_browser(ask: Callable[..., str]) -> dict[str, Any]:
    """Get the browser. Returns the state once nothing goes on any more."""
    begin_to_get(ask)
    end, shown = time.monotonic() + MINUTES * 60, -1
    while (state := state_of(ask))["busy"]:
        assert time.monotonic() < end, f"it was not done after {MINUTES} minutes: {state}"
        build = state["build"]
        if (part := build["received"] * 4 // max(1, build["size"])) != shown:
            shown = part
            print(f"{build['step'] or 'beginning'}: {build['received'] / 1e6:.0f} of {build['size'] / 1e6:.0f} MB", flush=True)
        time.sleep(0.5)
    return state


def get_it_with_help(ask: Callable[..., str]) -> dict[str, Any]:
    """Get the browser, and do what the app asks for when the system lacks something. Each thing once."""
    done: set[str] = set()
    while (state := get_the_browser(ask))["source"] != "own":
        command, why = state["build"]["command"], state["build"]["error"] or state["build"]["problem"]
        print(f"The app says: {why}\nIt names this command: {command or 'none'}", flush=True)
        assert command.startswith("sudo ") and command not in done, f"no browser: {state}"
        done.add(command)
        # As pasted into a terminal, where somebody answers apt with yes
        subprocess.run(["bash", "-c", command], input="y\n" * 3, text=True, check=True)
    return state


def look_at_a_page(ask: Callable[..., str], project: Path) -> None:
    """Let the stand-in model open a page, press its button and look at it, with the tool that every model has."""
    (project / "index.html").write_text(PAGE, "utf-8")
    ask("/settings", {"custom_url": serve_model(STEPS), "browser_tool": True, "page_check": False, "auto_index_graph": False}, "PATCH")
    chat = json.loads(
        ask("/sessions", {"workspace_root": str(project), "provider": "openai_compat", "active_model_id": "stand-in", "terminal_mode": "bypass"})
    )
    results = results_of(ask(f"/sessions/{chat['id']}/chat", {"message": "Try the page index.html in the browser."}))
    for (_, asked), result in zip(STEPS, results, strict=True):
        print(f"--- {asked['action']}: ok={result['ok']}\n{(result.get('output') or result.get('error'))[:600]}", flush=True)
    assert all(result["ok"] for result in results)
    opened, _, passed, seen = (result["output"] for result in results)
    assert "Tea" in opened and passed.startswith("PASSED")
    assert "one single colour" not in seen and "Pour" in seen  # the picture in words, as a model without eyes reads it


def still_running(folder: str) -> list[str]:
    """What still runs out of this folder."""
    if sys.platform == "win32":
        said = subprocess.run(["tasklist", "/FI", "IMAGENAME eq chrome-headless-shell.exe", "/NH"], capture_output=True, text=True, check=False)
        return [line for line in said.stdout.splitlines() if "chrome-headless-shell" in line]
    said = subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, check=True)
    return [line[:200] for line in said.stdout.splitlines() if f"{folder}/.config" in line and "chrom" in line]


def main(program: list[str]) -> None:
    """Get the browser, use it, close the app, and see that nothing stays."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        project = Path(folder, "project")
        project.mkdir()
        # The machines of GitHub have browsers. The app may not take one of them
        environment = surroundings(folder) | {"HARNASS_BROWSER": "own"}
        with started(program, project, environment) as url:
            ask = asker(url)
            before = state_of(ask)
            assert before["source"] == "", f"there is a browser already: {before}"
            assert before["build"]["newest"] == read_pins()["chromium"].version, before
            state = get_it_with_help(ask)
            print(f"The app uses {state['program']}, version {state['version']}", flush=True)
            assert state["build"]["version"] == state["build"]["newest"]
            licence = Path(state["program"]).with_name("LICENSE.headless_shell")
            assert licence.is_file(), "the licence of the browser has to stay beside it, the README points there"
            look_at_a_page(ask, project)
        end = time.monotonic() + 10
        while left := still_running(folder):
            assert time.monotonic() < end, f"the app has ended, and this runs on: {left}"
            time.sleep(0.2)
        # Where the app has put it, the script that GitHub's tests use finds it too, and has nothing to download
        settings = Path(folder, ".config", "local-harness")
        found = asyncio.run(get(settings))
        assert found.resolve() == Path(state["program"]).resolve(), f"{found} is not {state['program']}"
    print("The app has got its own browser and has looked at a page with it.")


if __name__ == "__main__":
    main([str(Path(sys.argv[1]).absolute()), *sys.argv[2:]])
