"""The app in small, to be killed: it starts a stand-in for a browser as the app does, says which, and then does nothing.

    killed_app.py CONFIG_FOLDER listens|hangs [alone]
    killed_app.py CONFIG_FOLDER real PROGRAM

The stand-in "listens" when it ends with its pipe, as Chromium does, and "hangs" when it notices nothing. It has started
a program itself, as Chromium does for each page. With "alone", the system is not asked to end it with the app, as on
macOS, and the page hangs too. A "real" browser has one page that never stops working and one that is idle. Everything ends by itself after a
minute, so that a failed test leaves nothing behind.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).parents[2] / "backend"))

_SECONDS = 60.0


def page(manner: str) -> None:
    """A program that the browser has started. It ends when that one is gone, if it notices."""
    threading.Timer(_SECONDS, os._exit, [1]).start()
    if manner == "listens":
        sys.stdin.buffer.read()
        os._exit(0)
    time.sleep(_SECONDS)


def browser(manner: str, manner_of_page: str) -> None:
    threading.Timer(_SECONDS, os._exit, [1]).start()
    child = subprocess.Popen([sys.executable, __file__, "page", manner_of_page], stdin=subprocess.PIPE)
    print(json.dumps({"browser": os.getpid(), "page": child.pid}), flush=True)
    if manner == "listens":
        sys.stdin.buffer.read()
        os._exit(0)
    time.sleep(_SECONDS)


async def app(config: Path, manner: str, alone: bool) -> None:
    from harnass.runtime import browser_leftovers

    threading.Timer(_SECONDS, os._exit, [1]).start()
    async with browser_leftovers.kept(config, sys.executable) as own:
        if alone:
            own._before = ()
            own._job.end()
        process = await asyncio.create_subprocess_exec(
            *own.before(), sys.executable, __file__, "browser", manner, "hangs" if alone else "listens",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, start_new_session=sys.platform != "win32",
        )  # fmt: skip
        own.begun(process.pid)
        assert process.stdout
        said = json.loads(await process.stdout.readline())
        own.answered()
        (own.profile / "Cookies").write_text("something of a page", "utf-8")
        print(json.dumps({**said, "started": process.pid, "profile": str(own.profile)}), flush=True)
        await process.wait()


async def app_with_a_real_browser(config: Path, program: str) -> None:
    from harnass.engine.page_check import browser_env
    from harnass.runtime import browser_leftovers, cdp
    from harnass.runtime.devtools import FLAGS, SOFTWARE_FLAGS

    threading.Timer(_SECONDS, os._exit, [1]).start()
    start = asyncio.create_subprocess_exec
    async with browser_leftovers.kept(config, program) as own:

        async def start_and_say(*words: Any, **options: Any) -> asyncio.subprocess.Process:
            process = await start(*words, **options)
            own.begun(process.pid)
            return process

        asyncio.create_subprocess_exec = start_and_say
        words = [*own.before(), program, *dict.fromkeys((*FLAGS, *SOFTWARE_FLAGS, *browser_leftovers.CLEAN_FLAGS)), "about:blank"]
        connection = await cdp.start(words[0], words[1:], profile=own.profile, env=browser_env())
        own.answered()
        busy, _idle = await connection.new_tab(), await connection.new_tab()
        await busy.send("Runtime.evaluate", expression="setTimeout(() => { for (;;); }, 0)")
        found = (await connection.send("SystemInfo.getProcessInfo"))["processInfo"]
        said = {"started": connection.process.pid, "numbers": [p["id"] for p in found], "kinds": [p["type"] for p in found]}
        print(json.dumps({**said, "way": connection.way, "profile": str(own.profile)}), flush=True)
        await connection.process.wait()


if __name__ == "__main__":
    if sys.argv[1] == "page":
        page(sys.argv[2])
    elif sys.argv[1] == "browser":
        browser(*sys.argv[2:])
    elif sys.argv[2] == "real":
        asyncio.run(app_with_a_real_browser(Path(sys.argv[1]), sys.argv[3]))
    else:
        asyncio.run(app(Path(sys.argv[1]), sys.argv[2], "alone" in sys.argv[3:]))
