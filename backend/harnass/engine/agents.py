"""Multi-Agent Mode: several agents with roles work on one goal, for a model at a cloud service only.

Sequential: one agent at a time, each a normal model session with its role, and a short handoff to the next.
Parallel: independent tasks at the same time, each in its own Git worktree, with the files it owns. The work
comes back into the project only when no two agents changed the same file and Git sees no conflict. What does not
come back, also after a cancel or a used up budget, stays on the agent's branch until the user decides.

Every request goes through `BudgetedAdapter`: it refuses a request when the budget of tokens, estimated spend or
time is used up, counting the requests that are still running, and only for the session's own model. What a
request costs comes from the app's usage accounting, so nothing is counted twice and nothing is hidden.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, aclosing, suppress
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from harnass.config import HarnessConfig, TerminalMode
from harnass.engine.agent_policy import SPEND_NOTE, MultiAgentRefused, may_use_llm_agents
from harnass.engine.constitution import with_constitution
from harnass.engine.prompt import estimate_tokens
from harnass.models import LoadedModelInfo, SessionInfo, utc_now_iso
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.providers.cloud import longest_answer
from harnass.tools import git_ops

_log = logging.getLogger(__name__)

Role = Literal["architect", "developer", "reviewer", "tester", "debugger", "researcher"]
#: Short on purpose: every token is read again by each agent
ROLE_PROMPTS: dict[str, str] = {
    "architect": "You are the architect. Plan the change: files, interfaces, order. Change no code.",
    "developer": "You are the developer. Make the change with the edit tool, in small steps.",
    "reviewer": "You are the reviewer. Read the change and fix real mistakes only. Say what you found.",
    "tester": "You are the tester. Write or run the tests for the change and report what fails.",
    "debugger": "You are the debugger. Find the cause of what fails and fix it.",
    "researcher": "You are the researcher. Find the facts the others need and give them short, with sources.",
}
DEFAULT_SEQUENCE: tuple[str, ...] = ("architect", "developer", "reviewer", "tester")
#: These only read. All others have to change files or run commands
READING_ROLES = frozenset({"architect", "researcher"})
NO_PRICE = "The service does not tell its prices, so the spending limit cannot count. Only the token and time limits do."
_CANCELLED = "This agent was cancelled."
_HANDOFF_CHARS = 1_200
_LOOK_EVERY_S = 1.0  # how often a run looks whether it may still go on
_CLOSE_S = 8.0  # how long agents have to save their work when the app closes

AgentStatus = Literal["waiting", "running", "done", "failed", "cancelled", "blocked", "stopped", "conflict", "merged"]
_ENDED = frozenset({"done", "failed", "cancelled", "blocked", "stopped", "conflict", "merged"})


def role_system_prompt(role: str) -> str:
    """The system prompt of an agent that is asked on its own, with the rules every mode has."""
    return with_constitution(ROLE_PROMPTS[role])


class BudgetStop(ProviderError):
    """The budget of the run does not allow another request. The message is written for the user."""


class AgentLimits(BaseModel):
    """The limits of one run, as the user set them in Settings."""

    mode: Literal["sequential", "parallel"] = "sequential"
    max_agents: int = 4
    max_parallel: int = 2
    max_tokens: int = 200_000
    max_cost: float = 1.0
    max_minutes: int = 30

    @classmethod
    def of(cls, config: HarnessConfig) -> AgentLimits:
        return cls(
            mode=config.multi_agent_mode,
            max_agents=config.multi_agent_max_agents,
            max_parallel=config.multi_agent_max_parallel,
            max_tokens=config.multi_agent_max_tokens,
            max_cost=config.multi_agent_max_cost,
            max_minutes=config.multi_agent_max_minutes,
        )


class AgentBudget:
    """Tokens, estimated spend and time of one run. Requests that are still running count with what they may take."""

    def __init__(self, limits: AgentLimits, clock: Callable[[], float] = time.monotonic) -> None:
        self.limits, self._clock = limits, clock
        self.began = clock()
        self.used_tokens = 0
        self.used_cost = 0.0
        self._in_flight: dict[int, tuple[int, float]] = {}  # by ticket: the tokens it may take, and what it may cost
        self._next = 0
        self._ended = 0  # requests that are over
        self._changed = asyncio.Event()  # a new one each time that a request ends

    @property
    def in_flight(self) -> int:
        return len(self._in_flight)

    @property
    def seconds(self) -> float:
        return self._clock() - self.began

    def _cost_of(self, tokens: int) -> float:
        """What so many tokens cost, going by what the run has paid so far."""
        return tokens * self.used_cost / self.used_tokens if self.used_tokens else 0.0

    def why_not(self, want_tokens: int = 0, want_cost: float | None = None, *, others: bool = True) -> str:
        """Why one more request that may take this much must not start now. Empty when it may.

        Without `others`, as if the requests that are still running took nothing.
        """
        limits = self.limits
        if self.seconds >= limits.max_minutes * 60:
            return f"The time limit of {limits.max_minutes} minutes is reached."
        held = list(self._in_flight.values()) if others else []
        busy = f"would be passed with the {len(held)} requests still running"
        tokens = self.used_tokens + sum(t for t, _ in held)
        if tokens + want_tokens > limits.max_tokens:
            if held:
                return f"The token budget of {limits.max_tokens:,} {busy}."
            if tokens >= limits.max_tokens:
                return f"The token budget of {limits.max_tokens:,} is used up."
            left = limits.max_tokens - tokens
            return f"The token budget of {limits.max_tokens:,} has {left:,} left, and the next request may take {want_tokens:,}."
        cost = self.used_cost + sum(c for _, c in held)
        want = self._cost_of(want_tokens) if want_cost is None else want_cost
        if self.used_cost >= limits.max_cost:
            return f"The spending limit of {limits.max_cost:g} is reached ({SPEND_NOTE})."
        if cost + want > limits.max_cost:
            if held:
                return f"The spending limit of {limits.max_cost:g} {busy} ({SPEND_NOTE})."
            left = f"{limits.max_cost - cost:.2g} left, and the next request may cost {want:.2g}"
            return f"The spending limit of {limits.max_cost:g} has {left} ({SPEND_NOTE})."
        return ""

    def open(self, want_tokens: int, want_cost: float | None = None) -> int:
        """Hold room for one request, or raise `BudgetStop`."""
        if why := self.why_not(want_tokens, want_cost):
            raise BudgetStop(why)
        self._next += 1
        self._in_flight[self._next] = want_tokens, self._cost_of(want_tokens) if want_cost is None else want_cost
        return self._next

    async def wait_for_room(self, want_tokens: int, want_cost: float | None, cancel: asyncio.Event) -> int:
        """Hold room for one request, or raise `BudgetStop`.

        It waits for the requests on the way where only what they hold is missing. The very first request goes
        alone, because it shows what one really costs.
        """
        while self._in_flight and (not self._ended or self.why_not(want_tokens, want_cost)):
            if why := self.why_not(want_tokens, want_cost, others=False):
                raise BudgetStop(why)
            await _first_of(self._changed, cancel)
            if cancel.is_set():
                raise BudgetStop(_CANCELLED)
        return self.open(want_tokens, want_cost)

    def close(self, ticket: int, tokens: int, cost: float) -> None:
        """Count what a request took, in place of what it might have."""
        self._in_flight.pop(ticket, None)
        self.used_tokens += max(0, tokens)
        self.used_cost += max(0.0, cost)
        self._ended += 1
        self._changed.set()
        self._changed = asyncio.Event()

    def exhausted(self) -> str:
        """Why no new agent may begin. Empty while there is room."""
        return self.why_not(others=False) or ("The token budget is used up." if self.used_tokens >= self.limits.max_tokens else "")


async def _first_of(*events: asyncio.Event) -> None:
    """Wait until one of these happens."""
    waits = [asyncio.ensure_future(event.wait()) for event in events]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()


class AgentTask(BaseModel):
    """What one agent of a parallel run does, and which files are its own."""

    title: str = Field(min_length=1, max_length=200)
    details: str = Field(default="", max_length=2_000)
    role: Role = "developer"
    files: list[str] = Field(default_factory=list, max_length=50)  # the files and folders it may change; empty: any
    depends_on: list[str] = Field(default_factory=list)  # titles or ids of tasks that must be done first
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])


class AgentState(BaseModel):
    """One agent: what it does, how far it is, and what it took."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    number: int
    role: Role
    title: str
    status: AgentStatus = "waiting"
    note: str = ""
    files: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    changed: list[str] = Field(default_factory=list)
    tokens: int = 0
    cost: float = 0.0
    requests: int = 0
    in_flight: int = 0
    refused: int = 0  # actions that the permission mode of the chat did not allow without a question
    session_id: str = ""
    branch: str = ""
    worktree: str = ""
    started_at: str | None = None
    ended_at: str | None = None
    _cancel: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)
    _details: str = PrivateAttr(default="")
    _stop: str = PrivateAttr(default="")  # why the budget ended it
    _needs: list[AgentState] = PrivateAttr(default_factory=list)  # the agents whose work it starts from
    _start: str = PrivateAttr(default="")  # the commit it began at
    _names: list[str] = PrivateAttr(default_factory=list)  # what it changed, named from the top of the repository
    _unsaved: bool = PrivateAttr(default=False)  # its work could not be committed, so only its folder has it
    _words: str = PrivateAttr(default="")  # its last answer

    def comes_after(self, other: AgentState) -> bool:
        """Whether it started from the work of the other one, also through a third."""
        return any(need is other or need.comes_after(other) for need in self._needs)

    @property
    def cancel(self) -> asyncio.Event:
        return self._cancel

    def end(self, status: AgentStatus, note: str = "") -> None:
        self.status, self.ended_at = status, utc_now_iso()
        self.note = note or self.note


#: Runs one agent: a normal model session with its role, in `workspace`. Returns the agent's last answer
AgentRunner = Callable[["MultiAgentRun", AgentState, str, Path], Awaitable[str]]
#: What the app's usage accounting holds for a session so far, summed over currencies
Spent = Callable[[str], Awaitable[float]]


class BudgetedAdapter(BaseProviderAdapter):
    """The model adapter of one agent: same model, same accounting, but within the budget of the run."""

    def __init__(self, inner: BaseProviderAdapter, run: MultiAgentRun, agent: AgentState) -> None:
        self.inner, self.run, self.agent = inner, run, agent

    async def list_models(self) -> list[LoadedModelInfo]:
        return await self.inner.list_models()

    async def health_check(self) -> bool:
        return await self.inner.health_check()

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        return await self.inner.count_tokens(request)

    def is_away(self, model_id: str) -> bool:
        return self.inner.is_away(model_id)

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        run, agent = self.run, self.agent
        if request.model_id != run.session.active_model_id:
            raise BudgetStop("An agent may only ask the model of this chat.")  # never another model, never silently
        if not run.cancelled.is_set() and (why := await run.why_stop()):
            run.cancel_all(why)
        if agent.cancel.is_set() or run.cancelled.is_set():
            raise BudgetStop(_CANCELLED)
        # The most that it can take: all that is sent, and the longest answer with its thinking
        read = sum(estimate_tokens(json.dumps(part, default=str)) for part in (request.messages, request.tools) if part)
        write = longest_answer(request, run.model)
        price = run.model.price if run.model else None
        want = read + write
        try:
            ticket = await run.budget.wait_for_room(want, price.cost(read, 0, write) if price else None, agent.cancel)
        except BudgetStop as stop:
            agent._stop = "" if agent.cancel.is_set() else str(stop)
            raise
        agent._stop = ""
        agent.requests += 1
        agent.in_flight += 1
        prompt = written = 0
        before = await run.spent(agent)
        try:
            async with aclosing(self.inner.stream_chat(request, cancel_event or agent.cancel)) as chunks:
                async for chunk in chunks:
                    prompt = chunk.prompt_tokens or prompt
                    written = chunk.completion_tokens or written
                    yield chunk
        finally:
            agent.in_flight -= 1
            cost = max(0.0, await run.spent(agent) - before)
            # Without a count from the service, what the request might have taken counts
            tokens = prompt + written or want
            run.budget.close(ticket, tokens, cost)
            agent.tokens += tokens
            agent.cost += cost


class MultiAgentRun:
    """One run of Multi-Agent Mode for one chat. It refuses to exist where the policy does not allow it."""

    def __init__(
        self,
        *,
        config: HarnessConfig,
        session: SessionInfo,
        runner: AgentRunner,
        spent: Spent,
        workspace: Path | None = None,
        limits: AgentLimits | None = None,
        clock: Callable[[], float] = time.monotonic,
        model: LoadedModelInfo | None = None,
    ) -> None:
        allowed, why = may_use_llm_agents(config, session)
        if not allowed:
            raise MultiAgentRefused(why)
        self.id = uuid.uuid4().hex[:10]
        self.config, self.session, self.runner = config, session, runner
        self._spent = spent
        self.workspace = workspace or Path(session.workspace_root)
        self.limits = limits or AgentLimits.of(config)
        self.budget = AgentBudget(self.limits, clock)
        self.agents: list[AgentState] = []
        self.status: Literal["running", "done", "failed", "stopped", "cancelled", "conflict"] = "running"
        self.note = ""
        self.cancelled = asyncio.Event()
        self.model = model  # what the service says of the model, such as its price
        self.place = self.workspace  # what only this run may change: the project, or its whole repository
        self.why_stop: Callable[[], Awaitable[str]] = _nothing  # why the run may not go on, such as a mode turned off
        self.on_gone: Callable[[str], Awaitable[object]] | None = None  # the branch of this agent's session is gone
        self.on_end: Callable[[], Awaitable[None]] | None = None
        self._began_at = self._branch = ""
        self._worktrees = asyncio.Lock()  # Git breaks when it makes two at the same moment

    # ------------------------------------------------------------------ agents, money and stopping

    def add_agent(self, role: str, title: str, *, files: Sequence[str] = (), depends_on: Sequence[str] = ()) -> AgentState:
        """One more agent, as long as the limits allow it."""
        if role not in ROLE_PROMPTS:
            raise MultiAgentRefused(f"There is no role {role!r}.")
        if len(self.agents) >= self.limits.max_agents:
            raise MultiAgentRefused(f"A run has at most {self.limits.max_agents} agents, as set in Settings.")
        agent = AgentState(number=len(self.agents) + 1, role=role, title=title, files=list(files), depends_on=list(depends_on))
        self.agents.append(agent)
        return agent

    def adapter_for(self, agent: AgentState, inner: BaseProviderAdapter) -> BudgetedAdapter:
        return inner if isinstance(inner, BudgetedAdapter) and inner.agent is agent else BudgetedAdapter(inner, self, agent)

    async def spent(self, agent: AgentState) -> float:
        if not agent.session_id:
            return agent.cost
        try:
            return await self._spent(agent.session_id)
        except Exception:  # the accounting must never stop the work; the next request counts again
            _log.exception("What an agent spent could not be read")
            return agent.cost

    def cancel(self, agent_id: str) -> bool:
        """Stop one agent. Returns False for an agent that is not there or has ended."""
        agent = next((a for a in self.agents if a.id == agent_id), None)
        if agent is None or agent.status in _ENDED:
            return False
        agent.cancel.set()
        if agent.status == "waiting":
            agent.end("cancelled", "Cancelled before it began.")
        return True

    def cancel_all(self, note: str = "Cancelled.") -> None:
        self.cancelled.set()
        self.note = self.note or note
        for agent in self.agents:
            agent.cancel.set()
            if agent.status == "waiting":
                agent.end("cancelled", "Cancelled before it began.")

    @property
    def price_known(self) -> bool:
        return bool(self.model and self.model.price) or self.budget.used_cost > 0

    def progress(self) -> dict[str, Any]:
        """What the panel shows: every agent, what it took, and the totals of the run."""
        budget = self.budget
        return {
            "id": self.id,
            "session_id": self.session.id,
            "model_id": self.session.active_model_id,
            "mode": self.limits.mode,
            "status": self.status,
            "note": self.note,
            "limits": self.limits.model_dump(),
            "used_tokens": budget.used_tokens,
            "used_cost": round(budget.used_cost, 6),
            "in_flight": budget.in_flight,
            "seconds": round(budget.seconds),
            "spend_note": SPEND_NOTE,
            "price_note": "" if self.price_known else NO_PRICE,
            "agents": [agent.model_dump() for agent in self.agents],
        }

    async def _one(self, agent: AgentState, prompt: str, workspace: Path) -> str:
        """Run one agent and give it the status that fits how it ended."""
        if agent.status in _ENDED:
            return ""
        if agent.cancel.is_set() or self.cancelled.is_set():
            agent.end("cancelled", "Cancelled before it began.")
            return ""
        if why := self.budget.exhausted():
            agent.end("stopped", why)
            return ""
        agent.status, agent.started_at = "running", utc_now_iso()
        try:
            text = await self.runner(self, agent, prompt, workspace)
        except BudgetStop as stop:
            agent.end("cancelled" if agent.cancel.is_set() else "stopped", str(stop))
            return ""
        except asyncio.CancelledError:
            agent.end("cancelled", "Cancelled.")
            raise
        except Exception as exc:  # one agent's error ends that agent, not the app
            status: AgentStatus = "cancelled" if agent.cancel.is_set() else "stopped" if agent._stop else "failed"
            agent.end(status, agent._stop or str(exc)[:300] or type(exc).__name__)
            return ""
        if agent.cancel.is_set():
            agent.end("cancelled", "Cancelled.")
            return ""
        if agent._stop:
            agent.end("stopped", agent._stop)
            return ""
        agent._words = text
        agent.end("done", _first_line(text))
        return text

    async def _watch(self) -> None:
        """End the run when its time is up or when it may not go on, also in the middle of a request."""
        while True:
            left = self.limits.max_minutes * 60 - self.budget.seconds
            if left <= 0:
                return self.cancel_all(f"The time limit of {self.limits.max_minutes} minutes is reached.")
            await asyncio.sleep(min(left, _LOOK_EVERY_S))
            if why := await self.why_stop():
                return self.cancel_all(why)

    async def _timed(self, work: Awaitable[None]) -> None:
        watch = asyncio.create_task(self._watch())
        try:
            await work
        finally:
            watch.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await watch

    # ------------------------------------------------------------------ before the start

    def check_roles(self, roles: Sequence[str]) -> None:
        """Refuse roles that the limits or the permission mode of the chat do not allow. Nothing was asked yet."""
        if len(roles) > self.limits.max_agents:
            raise MultiAgentRefused(
                f"These are {len(roles)} agents, and a run has at most {self.limits.max_agents}, as set in Settings."
            )
        writers = list(dict.fromkeys(role for role in roles if role not in READING_ROLES))
        if writers and self.session.terminal_mode in (TerminalMode.BASIC, TerminalMode.ADVANCED):
            mode = "Only read and test" if self.session.terminal_mode == TerminalMode.BASIC else "Ask before edits"
            raise MultiAgentRefused(
                f"This chat is set to '{mode}'. Nobody can answer the questions of an agent, so these could change nothing: "
                f"{', '.join(writers)}. Choose 'Accept edits' or 'Full access' next to the message box, or only the roles "
                f"{' and '.join(sorted(READING_ROLES))}."
            )

    async def check_project(self) -> None:
        """Refuse a parallel run in a project that its work could not come back to. Nothing was asked yet."""
        try:
            root = await git_ops.repo_root(self.workspace)
            if root is None or not await git_ops.has_commit(root):
                raise MultiAgentRefused("Parallel agents need a Git repository with at least one commit.")
            await git_ops.merged_tree(root, "HEAD", "HEAD", "HEAD")  # an old Git could not bring the work back
            if changed := await _changed_by_user(root):
                raise MultiAgentRefused(
                    "Your project has changes that are not committed. Agents would not see them, and their work could not be "
                    f"merged. Commit or stash them first: {', '.join(changed[:5])}{' …' if len(changed) > 5 else ''}"
                )
        except git_ops.GitError as exc:
            raise MultiAgentRefused(str(exc)) from exc
        self.place = root

    # ------------------------------------------------------------------ sequential

    async def run_sequential(self, goal: str, roles: Sequence[str] = DEFAULT_SEQUENCE) -> None:
        """One agent after the other in the project, each with a short handoff from the one before."""
        await self._timed(self._sequence(goal, roles))

    async def _sequence(self, goal: str, roles: Sequence[str]) -> None:
        planned = [self.add_agent(role, f"{role.capitalize()}: {_first_line(goal, 80)}") for role in roles]
        handoff = ""
        for agent in planned:
            prompt = _prompt(agent.role, goal, handoff=handoff, before=planned[agent.number - 2].role if handoff else "")
            text = await self._one(agent, prompt, self.workspace)
            if agent.status != "done":
                for later in planned[agent.number :]:
                    if later.status == "waiting":
                        later.end("stopped", f"Agent {agent.number} did not finish.")
                break
            handoff = text.strip()[-_HANDOFF_CHARS:]
        self._finish()

    # ------------------------------------------------------------------ parallel

    async def run_parallel(self, goal: str, tasks: Sequence[AgentTask]) -> None:
        """Independent tasks at the same time, each in its own worktree. The work comes back only without conflicts."""
        await self._timed(self._parallel(goal, tasks))

    def check_tasks(self, tasks: Sequence[AgentTask]) -> dict[str, str]:
        """Refuse a list that the limits do not allow, or whose order cannot work. Returns each name's task id."""
        if not tasks:
            raise MultiAgentRefused("A parallel run needs at least one task.")
        if len(tasks) + len(self.agents) > self.limits.max_agents:
            raise MultiAgentRefused(f"A run has at most {self.limits.max_agents} agents, as set in Settings.")
        if len({task.id for task in tasks}) < len(tasks):
            raise MultiAgentRefused("A task is in the list twice.")
        by_name = {**{task.title: task.id for task in tasks}, **{task.id: task.id for task in tasks}}
        if unknown := [d for task in tasks for d in task.depends_on if d not in by_name]:
            raise MultiAgentRefused(f"These tasks are not in the list: {', '.join(unknown)}.")
        needs = {task.id: {by_name[d] for d in task.depends_on} for task in tasks}
        while needs:  # take away what can begin, until nothing is left or only a circle
            free = [one for one, wanted in needs.items() if not wanted & needs.keys()]
            if not free:
                raise MultiAgentRefused("The tasks wait for each other in a circle.")
            for one in free:
                del needs[one]
        return by_name

    async def _parallel(self, goal: str, tasks: Sequence[AgentTask]) -> None:
        by_name = self.check_tasks(tasks)
        root = await git_ops.repo_root(self.workspace)
        if root is None:
            self.status, self.note = "failed", "Parallel agents need a Git repository with at least one commit."
            return
        self._began_at, self._branch = await git_ops.head_commit(root), await git_ops.current_branch(root)
        names = {task.id: task.title for task in tasks}
        agents = {task.id: self.add_agent(task.role, task.title, files=task.files, depends_on=task.depends_on) for task in tasks}
        for task in tasks:
            agents[task.id]._details = task.details
            agents[task.id]._needs = [agents[by_name[need]] for need in dict.fromkeys(task.depends_on)]
        finished = {task.id: asyncio.Event() for task in tasks}
        room = asyncio.Semaphore(self.limits.max_parallel)

        async def work(task: AgentTask) -> None:
            agent = agents[task.id]
            try:
                for need in task.depends_on:
                    await finished[by_name[need]].wait()
                failed = [names[by_name[need]] for need in task.depends_on if agents[by_name[need]].status != "done"]
                if failed and agent.status == "waiting":
                    agent.end("blocked", f"Waits for a task that did not finish: {', '.join(failed)}.")
                    return
                async with room:
                    await self._in_worktree(root, agent, goal)
            finally:
                finished[task.id].set()

        await asyncio.gather(*(work(task) for task in tasks))
        await self._integrate(root)

    async def _in_worktree(self, root: Path, agent: AgentState, goal: str) -> None:
        if agent.status in _ENDED or agent.cancel.is_set() or self.cancelled.is_set():
            if agent.status not in _ENDED:
                agent.end("cancelled", "Cancelled before it began.")
            return
        if why := self.budget.exhausted():
            agent.end("stopped", why)
            return
        try:
            folder = await self._make_worktree(root, agent)
        except git_ops.GitError as exc:
            agent.end("failed", f"No worktree: {exc}")
            return
        if folder is None:
            return
        await self._one(agent, _prompt(agent.role, goal, task=agent.title, details=agent._details, files=agent.files), folder)
        await self._save_work(root, agent)

    async def _make_worktree(self, root: Path, agent: AgentState) -> Path | None:
        """A worktree with the work of the agents it waited for. Returns the chat's project in it."""
        first, *others = [need.branch for need in agent._needs if need.branch] or [""]
        async with self._worktrees:
            place = await git_ops.create_worktree(
                root, session_id=f"agents-{self.id}-{agent.number}", title=f"agent-{agent.role}", start_at=first or self._began_at
            )
        agent.branch, agent.worktree = place.branch, place.worktree_path
        top = Path(place.worktree_path)
        for branch in others:
            if clash := await git_ops.bring_in(top, branch):
                agent.end("conflict", f"The tasks it waits for do not fit together. Git sees a conflict in {', '.join(clash[:5])}.")
                return None
        agent._start = await git_ops.head_commit(top)
        folder = top / self._inside(root)
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _inside(self, root: Path) -> PurePosixPath:
        """Where the chat's project is in its repository."""
        return PurePosixPath(self.workspace.resolve().relative_to(root).as_posix())

    async def _save_work(self, root: Path, agent: AgentState) -> None:
        """Commit what an agent wrote on its branch, however it ended, and see whether these files are its own."""
        try:
            message = f"Agent {agent.number} ({agent.role}): {agent.title}"
            agent._names = await git_ops.commit_agent_work(Path(agent.worktree), message, agent._start)
        except git_ops.GitError as exc:
            agent._unsaved = True
            status = agent.status if agent.status != "done" else "failed"
            agent.end(status, f"Its work could not be committed. It stays in the folder {agent.worktree}. Git says: {str(exc)[:200]}")
            return
        start = "" if (inside := self._inside(root)) == PurePosixPath(".") else f"{inside}/"
        agent.changed = [name.removeprefix(start) for name in agent._names]
        foreign = [n for n in agent._names if not n.startswith(start) or not _owns(agent.files, n.removeprefix(start))]
        if foreign and agent.status == "done":
            agent.end("conflict", f"Changed files that are not its own: {', '.join(foreign[:5])}.")

    async def _integrate(self, root: Path) -> None:
        """Bring the work back, one agent after the other. On any conflict nothing is merged and the run stops."""
        try:
            if self.cancelled.is_set():
                self.note = f"{self.note} Nothing was merged.".strip()
            elif why := await self._why_not_merge(root):
                self.note = why
            else:
                await self._merge(root)
            self._finish()
        finally:
            await self._tidy(root)

    def _finished(self) -> list[AgentState]:
        """The agents whose work can be merged, those that others started from first."""
        done, left = [], [a for a in self.agents if a.status == "done" and a.changed]
        while left:
            free = [a for a in left if not any(a.comes_after(other) for other in left)]
            done, left = done + free, [a for a in left if a not in free]
        return done

    async def _why_not_merge(self, root: Path) -> str:
        """Look for conflicts, and for what the user did meanwhile. Nothing in the project changes."""
        done = self._finished()
        for agent in done:
            for other in done:
                shared = [] if agent is other or agent.comes_after(other) or other.comes_after(agent) else set(agent._names) & set(other._names)
                if shared:
                    agent.end("conflict", f"{sorted(shared)[0]} was also changed by agent {other.number}.")
        try:
            tree = "HEAD"
            for agent in [a for a in done if a.status == "done"]:
                merged, clash = await git_ops.merged_tree(root, tree, agent._start, agent.branch)
                if clash:
                    agent.end("conflict", f"Git sees a conflict in {', '.join(clash[:5])}.")
                else:
                    tree = merged
            if any(a.status == "conflict" for a in self.agents):
                self.status = "conflict"
                return "Nothing was merged, because agents' work conflicts. Each agent's work stays on its branch."
            if (now := await git_ops.current_branch(root)) != self._branch:
                self.status = "stopped"
                return f"Nothing was merged, because the project is on {now} now, and the agents began on {self._branch}."
            if await _changed_by_user(root):
                self.status = "stopped"
                return "Nothing was merged: commit or stash your own changes first. The work stays on the agents' branches."
            if done and (why := await git_ops.why_tree_does_not_fit(root, tree)):
                self.status = "conflict"
                return f"Nothing was merged, because files of your project are in the way. The work stays on the agents' branches. Git says: {why}"
        except git_ops.GitError as exc:
            self.status = "conflict"
            return f"Nothing was merged, because the merge could not be checked: {str(exc)[:300]}"
        return ""

    async def _merge(self, root: Path) -> None:
        for agent in self._finished():
            try:
                # Anew for each, because a hook of the project may have changed something with the commit before
                tree, clash = await git_ops.merged_tree(root, "HEAD", agent._start, agent.branch)
                if clash:
                    raise git_ops.GitError(f"Git sees a conflict in {', '.join(clash[:5])}.")
                await git_ops.commit_tree_as(root, tree, f"Agent {agent.number} ({agent.role}): {agent.title}")
            except git_ops.GitError as exc:
                agent.end("conflict", str(exc)[:300])
                self.status, self.note = "conflict", f"The merge stopped at agent {agent.number}. What came before it is merged."
                return
            agent.status = "merged"

    async def _tidy(self, root: Path) -> None:
        """Take away the worktrees that are not needed any more. One with work that was not merged stays, with its branch."""
        for agent in self.agents:
            if not agent.worktree:
                continue
            if agent.status == "merged" or not (agent.changed or agent._unsaved):
                with suppress(git_ops.GitError):
                    await git_ops.discard_worktree(root, Path(agent.worktree), agent.branch)
                agent.worktree = agent.branch = ""
                if self.on_gone and agent.session_id:
                    await self.on_gone(agent.session_id)
            elif not agent._unsaved:
                agent.note = f"{agent.note} Its work is on the branch {agent.branch}.".strip()

    def _finish(self) -> None:
        if self.status != "running":
            return
        ended = {a.status for a in self.agents}
        if self.cancelled.is_set() or ended == {"cancelled"}:
            self.status = "cancelled"
        elif ended & {"failed"}:
            self.status = "failed"
        elif ended & {"stopped", "blocked", "cancelled"}:
            self.status = "stopped"
            self.note = self.note or next((a.note for a in self.agents if a.status in ("stopped", "cancelled")), "")
        else:
            self.status = "done"


class AgentRuns:
    """The runs of all chats: at most one each. Each runs in the background, so the panel asks for its progress."""

    def __init__(self) -> None:
        self.runs: dict[str, MultiAgentRun] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def get(self, session_id: str) -> MultiAgentRun | None:
        return self.runs.get(session_id)

    def running(self, session_id: str) -> bool:
        task = self._tasks.get(session_id)
        return task is not None and not task.done()

    def in_the_way(self, place: Path, session: SessionInfo) -> bool:
        """Whether the agents of another chat are at work in this folder. Only one may write there at a time."""
        return any(
            overlap(run.place, run.session, place, session)
            for chat, run in self.runs.items()
            if chat != session.id and self.running(chat)
        )

    @property
    def any_running(self) -> bool:
        return any(not task.done() for task in self._tasks.values())

    def cancel_everything(self, note: str) -> None:
        for chat, run in self.runs.items():
            if self.running(chat):
                run.cancel_all(note)

    async def start(
        self, run: MultiAgentRun, work: Awaitable[None], hold: AbstractAsyncContextManager[asyncio.Event] | None = None
    ) -> None:
        """Let the agents work in the background. `hold` keeps the chat for them, and its event is Stop."""
        held = AsyncExitStack()
        try:
            if self.running(run.session.id):
                raise MultiAgentRefused("Agents are already at work in this chat. Cancel them first.")
            stop = await held.enter_async_context(hold) if hold else asyncio.Event()
        except Exception:
            close = getattr(work, "close", None)
            if callable(close):
                close()  # it never began
            raise
        self.runs[run.session.id] = run

        async def on_stop() -> None:
            await stop.wait()
            run.cancel_all("Stopped.")

        async def guarded() -> None:
            watch = asyncio.create_task(on_stop())
            async with held:
                try:
                    await work
                except Exception as exc:
                    _log.exception("A multi-agent run ended with an error")
                    run.status, run.note = "failed", f"The run stopped because of an error in the app: {str(exc)[:200]}"
                finally:
                    watch.cancel()
                    run._finish()
                if run.on_end:
                    try:
                        await run.on_end()
                    except Exception:
                        _log.exception("The result of a multi-agent run could not be written back")

        self._tasks[run.session.id] = asyncio.create_task(guarded())

    async def close(self) -> None:
        """End all runs. The agents get a moment to save what they wrote on their branches."""
        self.cancel_everything("The app was closed.")
        if waiting := [task for task in self._tasks.values() if not task.done()]:
            await asyncio.wait(waiting, timeout=_CLOSE_S)
        for task in self._tasks.values():
            task.cancel()
        for task in self._tasks.values():
            with suppress(asyncio.CancelledError, Exception):
                await task


def overlap(one: Path, first: SessionInfo, two: Path, second: SessionInfo) -> bool:
    """Whether two chats would write into the same files. A chat with a worktree of its own only meets its equal."""
    if one == two:
        return True
    return not first.worktree_branch and not second.worktree_branch and (one in two.parents or two in one.parents)


async def _nothing() -> str:
    return ""


async def _changed_by_user(root: Path) -> list[str]:
    """The files of a project that are changed and not committed. New ones that Git does not know do not count."""
    return [file.path for file in (await git_ops.get_status(root)).files if not file.untracked]


def tasks_of_job(job: Any, most: int = 12) -> list[AgentTask]:
    """The first tasks of a long job that are ready now, for a parallel run. Uses the order of phase 8 where it is there."""
    ready = getattr(job, "ready_tasks", None)
    # A job whose tasks name no order goes one task after the other, so only its next task is free to start
    ordered = callable(ready) and bool(getattr(job, "has_dependencies", False))
    chosen = (ready() if ordered else [t for t in job.tasks if not t.finished][:1])[:most]
    # What a ready task waited for is done already, so nothing of it is in this list
    here = {t.id for t in chosen}
    return [
        AgentTask(
            id=t.id, title=t.title[:200], details=t.details[:2_000],
            depends_on=[need for need in getattr(t, "depends_on", None) or [] if need in here],
        )
        for t in chosen
    ]  # fmt: skip


def _owns(files: Sequence[str], name: str) -> bool:
    """Whether a changed file belongs to an agent. No list means that every file does."""
    if not files:
        return True
    path = PurePosixPath(name)
    for owned in files:
        mine = PurePosixPath(owned.replace("\\", "/").strip("/"))
        if path == mine or mine in path.parents:
            return True
    return False


def _first_line(text: str, most: int = 200) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return line if len(line) <= most else f"{line[: most - 1]}…"


def _prompt(role: str, goal: str, *, handoff: str = "", before: str = "", task: str = "", details: str = "", files: Sequence[str] = ()) -> str:
    """The message one agent gets: its role, the goal, its part, and what the agent before it handed over."""
    parts = [ROLE_PROMPTS[role], f"Goal: {goal.strip()}"]
    if task:
        parts.append(f"Your task: {task}\n{details}".strip())
    if files:
        parts.append(f"Change only these files: {', '.join(files)}")
    if handoff:
        parts.append(f"Handoff from the {before}:\n{handoff}")
    parts.append("End with a short handoff: what you did and what is left.")
    return "\n\n".join(parts)
