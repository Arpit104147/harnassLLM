"""Keeps the computer from falling asleep while a long job runs."""

from __future__ import annotations

import asyncio
import shutil
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress


_END_S = 2.0


@asynccontextmanager
async def keep_awake() -> AsyncIterator[None]:
    """Hold off sleep, where systemd can do that. Closing the lid still works as the user set it.

    The helper only waits for the end of its input. That comes when this is left, and also when
    the app dies, so it can never keep the computer awake for nothing.
    """
    helper = None
    if (inhibit := shutil.which("systemd-inhibit")) and (wait := shutil.which("cat")):
        with suppress(OSError):
            helper = await asyncio.create_subprocess_exec(
                inhibit, "--what=idle:sleep", "--who=harnassLLM", "--why=A long job is running", wait,
                stdin=PIPE, stdout=DEVNULL, stderr=DEVNULL,
            )  # fmt: skip
    try:
        yield
    finally:
        if helper is not None and helper.stdin is not None:
            helper.stdin.close()
            try:
                await asyncio.wait_for(helper.wait(), _END_S)
            except TimeoutError:  # systemd itself does not answer
                helper.kill()
