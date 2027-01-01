"""Gets the app's own browser as the app does: the pinned build, its checksum, and one start to see that it works.

    python installer/get_browser.py FOLDER

The browser goes into `FOLDER/browsers/`, where the app would have it with FOLDER as its settings folder. One that is
there already is only started once more. The path of its program is all that is written to the output, so that a shell
can keep it. Everything else goes to the error channel. The tests on GitHub and the check of the finished packages use this.
"""

import argparse
import asyncio
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.append(str(ROOT / "backend"))
from harnass.engine.page_check import browser_env
from harnass.runtime import cdp
from harnass.runtime.browser_builds import BrowserBuilds, BuildError, read_pins
from harnass.runtime.devtools import FLAGS, SOFTWARE_FLAGS

# A fresh program is looked through by Windows and macOS before its first start, which can take long on a busy machine
_FIRST_START_SECONDS = 60.0


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


async def start_once(program: Path) -> str:
    """Start the browser with the options of the app, and return what it calls itself."""
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="get-browser-", ignore_cleanup_errors=True) as profile:
        args = [*FLAGS, *SOFTWARE_FLAGS, "about:blank"]
        connection = await cdp.start(str(program), args, profile=Path(profile), env=browser_env())
        try:
            said = str(connection.version["product"])
            _say(f"{said} answered {time.monotonic() - began:.1f} s after its start, through a {connection.way}.")
            return said
        finally:
            await connection.close()


async def get(folder: Path, pins: Path | None = None) -> Path:
    """Return the program of the pinned browser, which is downloaded first if it is not there yet."""
    builds = BrowserBuilds(folder, start=start_once, pins=read_pins(pins) if pins else None)
    state = builds.state()
    _say(f"Getting {state.engine} {state.newest}, {state.size / 1e6:.0f} MB.")
    shown = 0

    def progress(received: int) -> None:
        nonlocal shown
        if received * 4 >= (shown + 1) * state.size:
            shown = received * 4 // state.size
            _say(f"{received / 1e6:.0f} MB are here.")

    return await builds.fetch(on_progress=progress)


def main(words: list[str]) -> int:
    asked = argparse.ArgumentParser(description="Get the app's own browser.")
    asked.add_argument("folder", type=Path)
    asked.add_argument("--pins", type=Path, help="another list of builds than that of the app")
    options = asked.parse_args(words)
    cdp.START_SECONDS = _FIRST_START_SECONDS
    try:
        program = asyncio.run(get(options.folder, options.pins))
    except BuildError as exc:
        _say(str(exc))
        if exc.command:
            _say(f"This helps: {exc.command}")
        return 1
    sys.stdout.reconfigure(newline="\n")  # type: ignore[union-attr]  a shell on Windows would take the other sign as part of the path
    print(program)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
