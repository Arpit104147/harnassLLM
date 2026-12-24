"""Runs the project's tests around an answer that changes files, so that the model learns what broke."""

from __future__ import annotations

import asyncio
from pathlib import Path

from harnass.engine.checks import CheckResult, Verdict, judge, run_check
from harnass.engine.project_facts import find_test_command
from harnass.models import SessionInfo
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.tools.pty_runner import PtyTerminalRunner

_SECONDS = 300


class AnswerTests:
    """The tests of one answer: a run before its first change, to compare the later ones with."""

    def __init__(self, terminal: PtyTerminalRunner, session: SessionInfo, cancel: asyncio.Event) -> None:
        self.terminal = terminal
        self.session = session
        self.cancel = cancel
        self.command: str | None = None  # None until it was looked for
        self._before: CheckResult | None = None

    @property
    def ready(self) -> bool:
        return self._before is not None

    async def before(self) -> None:
        """Run the tests as the project is now. Without tests, or a command that needs a yes, do nothing."""
        if self.command is not None:
            return
        root = Path(self.session.workspace_root)
        found = await asyncio.to_thread(find_test_command, root)
        rules = TerminalPolicyEngine.evaluate(found, root, root, self.session.terminal_mode) if found else None
        self.command = found if rules and rules.allowed and not rules.requires_approval else ""
        if self.command:
            result = await self._run()
            self._before = result if result.ran else None

    async def after(self) -> Verdict:
        """Run them again and compare. Only what fails since the first run counts."""
        after = await self._run()
        verdict = judge(self._before, after)
        if not verdict.good:
            verdict.for_model += "\n\nFind the cause and fix it. Do not weaken the tests."
        return verdict

    async def _run(self) -> CheckResult:
        return await run_check(
            self.terminal, self.session, self.command or "", timeout_s=_SECONDS, cancel_event=self.cancel
        )
