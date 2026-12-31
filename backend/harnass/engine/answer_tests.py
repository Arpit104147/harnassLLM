"""Runs the project's tests around an answer that changes files, so that the model learns what broke."""

from __future__ import annotations

import asyncio
from pathlib import Path

from harnass.engine.checks import CheckResult, Verdict, judge, patience, run_check
from harnass.engine.project_facts import find_test_command
from harnass.models import SessionInfo
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.tools.pty_runner import PtyTerminalRunner

_SECONDS = 300
BENCHMARK_SECONDS = 180


class AnswerTests:
    """The tests of one answer: a run before its first change, to compare the later ones with."""

    def __init__(
        self,
        terminal: PtyTerminalRunner,
        session: SessionInfo,
        cancel: asyncio.Event,
        *,
        timeout_s: int = _SECONDS,
        allow_cold_cargo: bool = False,
    ) -> None:
        self.terminal = terminal
        self.session = session
        self.cancel = cancel
        self.timeout_s = timeout_s
        self.allow_cold_cargo = allow_cold_cargo
        self.command: str | None = None  # None until it was looked for
        self._before: CheckResult | None = None
        self.last: CheckResult | None = None  # the run after the answer, for the requirements
        self._found_late = False  # the answer wrote the first tests itself, so there is nothing to compare with

    @property
    def ready(self) -> bool:
        return self._before is not None or self._found_late

    async def _usable_command(self) -> str:
        root = Path(self.session.workspace_root)
        found = await asyncio.to_thread(find_test_command, root, allow_cold_cargo=self.allow_cold_cargo)
        rules = TerminalPolicyEngine.evaluate(found, root, root, self.session.terminal_mode) if found else None
        return found if rules and rules.allowed and not rules.requires_approval else ""

    async def look_again(self) -> None:
        """A project without tests before the answer may have some now, because the answer wrote them."""
        if self.command == "" and not self._found_late:
            self.command = await self._usable_command()
            self._found_late = bool(self.command)

    async def before(self) -> None:
        """Run the tests as the project is now. Without tests, or a command that needs a yes, do nothing."""
        if self.command is not None:
            return
        self.command = await self._usable_command()
        if self.command:
            result = await self._run()
            self._before = result if result.ran else None

    async def after(self) -> Verdict:
        """Run them again and compare. Only what fails since the first run counts."""
        after = self.last = await self._run()
        verdict = judge(self._before, after)
        if not verdict.good:
            verdict.for_model += "\n\nFind the cause and fix it. Do not weaken the tests."
        return verdict

    async def _run(self) -> CheckResult:
        return await run_check(
            self.terminal, self.session, self.command or "", timeout_s=patience(self._before, self.timeout_s),
            cancel_event=self.cancel,
        )  # fmt: skip
