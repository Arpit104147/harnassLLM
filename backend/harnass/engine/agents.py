"""Multi-Agent Mode: several agents with roles work on one goal, for a model at a cloud service only.

Sequential: one agent at a time, each a normal model session with its role, and a short handoff to the next.
Parallel: independent tasks at the same time, each in its own Git worktree, with the files it owns. The work
comes back into the project only when no two agents changed the same file and Git sees no conflict.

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
from contextlib import aclosing, suppress
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from harnass.config import HarnessConfig
from harnass.engine.agent_policy import SPEND_NOTE, MultiAgentRefused, may_use_llm_agents
from harnass.engine.constitution import with_constitution
from harnass.engine.prompt import estimate_tokens
from harnass.models import LoadedModelInfo, SessionInfo, utc_now_iso
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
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
_HANDOFF_CHARS = 1_200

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
        self._in_flight: dict[int, int] = {}  # by ticket: the tokens it may take
        self._next = 0

    @property
    def in_flight(self) -> int:
        return len(self._in_flight)

    @property
    def seconds(self) -> float:
        return self._clock() - self.began

    def _per_token(self) -> float:
        return self.used_cost / self.used_tokens if self.used_tokens else 0.0

    def why_not(self, want_tokens: int = 0) -> str:
        """Why one more request of `want_tokens` must not start now. Empty when it may."""
        limits = self.limits
        if self.seconds >= limits.max_minutes * 60:
            return f"The time limit of {limits.max_minutes} minutes is reached."
        held = sum(self._in_flight.values())
        if self.used_tokens + held + want_tokens > limits.max_tokens:
            if self.in_flight:
                return f"The token budget of {limits.max_tokens:,} would be passed with the {self.in_flight} requests still running."
            return f"The token budget of {limits.max_tokens:,} is used up."
        spend = self.used_cost + (held + want_tokens) * self._per_token()
        if self.used_cost >= limits.max_cost or spend > limits.max_cost:
            return f"The spending limit of {limits.max_cost:g} is reached ({SPEND_NOTE})."
        return ""

    def open(self, want_tokens: int) -> int:
        """Hold room for one request, or raise `BudgetStop`."""
        if why := self.why_not(want_tokens):
            raise BudgetStop(why)
        self._next += 1
        self._in_flight[self._next] = want_tokens
        return self._next

    def close(self, ticket: int, tokens: int, cost: float) -> None:
        """Count what a request took, in place of what it might have."""
        self._in_flight.pop(ticket, None)
        self.used_tokens += max(0, tokens)
        self.used_cost += max(0.0, cost)

    def exhausted(self) -> str:
        """Why no new agent may begin. Empty while there is room."""
        return self.why_not(0) or ("The token budget is used up." if self.used_tokens >= self.limits.max_tokens else "")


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
    session_id: str = ""
    branch: str = ""
    worktree: str = ""
    started_at: str | None = None
    ended_at: str | None = None
    _cancel: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)
    _details: str = PrivateAttr(default="")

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
        if agent.cancel.is_set() or run.cancelled.is_set():
            raise BudgetStop("This agent was cancelled.")
        want = estimate_tokens(json.dumps(request.messages, default=str)) + request.max_tokens
        ticket = run.budget.open(want)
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
            agent.end("cancelled" if agent.cancel.is_set() else "failed", str(exc)[:300] or type(exc).__name__)
            return ""
        if agent.cancel.is_set():
            agent.end("cancelled", "Cancelled.")
            return ""
        agent.end("done", _first_line(text))
        return text

    async def _watch_time(self) -> None:
        """End the run when its time is up, also in the middle of a request."""
        await asyncio.sleep(max(0.0, self.limits.max_minutes * 60 - self.budget.seconds))
        self.cancel_all(f"The time limit of {self.limits.max_minutes} minutes is reached.")

    async def _timed(self, work: Awaitable[None]) -> None:
        watch = asyncio.create_task(self._watch_time())
        try:
            await work
        finally:
            watch.cancel()
            with suppress(asyncio.CancelledError):
                await watch

    # ------------------------------------------------------------------ sequential

    async def run_sequential(self, goal: str, roles: Sequence[str] = DEFAULT_SEQUENCE) -> None:
        """One agent after the other in the project, each with a short handoff from the one before."""
        await self._timed(self._sequence(goal, roles))

    async def _sequence(self, goal: str, roles: Sequence[str]) -> None:
        planned = [self.add_agent(role, f"{role.capitalize()}: {_first_line(goal, 80)}") for role in roles[: self.limits.max_agents]]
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
        names = {task.id: task.title for task in tasks}
        agents = {task.id: self.add_agent(task.role, task.title, files=task.files, depends_on=task.depends_on) for task in tasks}
        for task in tasks:
            agents[task.id]._details = task.details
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
            place = await git_ops.create_worktree(root, session_id=f"agents-{self.id}-{agent.number}", title=f"agent-{agent.role}")
        except git_ops.GitError as exc:
            agent.end("failed", f"No worktree: {exc}")
            return
        agent.branch, agent.worktree = place.branch, place.worktree_path
        folder = Path(place.worktree_path)
        start = await git_ops.head_commit(folder)
        await self._one(agent, _prompt(agent.role, goal, task=agent.title, details=agent._details, files=agent.files), folder)
        if agent.status != "done":
            return
        try:
            agent.changed = await git_ops.commit_agent_work(folder, f"Agent {agent.number} ({agent.role}): {agent.title}", start)
        except git_ops.GitError as exc:
            agent.end("failed", f"Its work could not be committed: {exc}")
            return
        if outside := [name for name in agent.changed if not _owns(agent.files, name)]:
            agent.end("conflict", f"Changed files that are not its own: {', '.join(outside[:5])}.")

    async def _integrate(self, root: Path) -> None:
        """Bring the work back, one agent after the other. On any conflict nothing is merged and the run stops."""
        done = [a for a in self.agents if a.status == "done"]
        writers: dict[str, list[AgentState]] = {}
        for agent in done:
            for name in agent.changed:
                writers.setdefault(name, []).append(agent)
        for name, several in writers.items():
            if len(several) > 1:
                for agent in several:
                    agent.end("conflict", f"{name} was also changed by agent {', '.join(str(a.number) for a in several if a is not agent)}.")
        for agent in [a for a in done if a.status == "done" and a.changed]:
            try:
                if clash := await git_ops.merge_conflicts(root, agent.branch):
                    agent.end("conflict", f"Git sees a conflict in {', '.join(clash[:5])}.")
            except git_ops.GitError as exc:
                agent.end("conflict", f"The merge could not be checked: {exc}")
        if any(a.status == "conflict" for a in self.agents):
            self.status = "conflict"
            self.note = "Nothing was merged, because agents' work conflicts. Each agent's work stays in its worktree."
            return
        status = await git_ops.get_status(root)
        if any(not f.untracked for f in status.files):
            self.status, self.note = "stopped", "Nothing was merged: commit or stash your own changes first. The work stays in the worktrees."
            return
        for agent in [a for a in self.agents if a.status == "done"]:
            if agent.changed:
                try:
                    await git_ops.merge_agent_branch(root, agent.branch, f"Agent {agent.number} ({agent.role}): {agent.title}")
                except git_ops.GitError as exc:
                    agent.end("conflict", str(exc)[:300])
                    self.status, self.note = "conflict", f"The merge stopped at agent {agent.number}. What came before it is merged."
                    return
                agent.status = "merged"
            await self._drop(root, agent)
        for agent in self.agents:
            if agent.status in ("cancelled", "failed", "stopped", "blocked") and agent.worktree:
                await self._drop(root, agent)
        self._finish()

    async def _drop(self, root: Path, agent: AgentState) -> None:
        if agent.worktree:
            with suppress(git_ops.GitError):
                await git_ops.discard_worktree(root, Path(agent.worktree), agent.branch)
            agent.worktree = ""

    def _finish(self) -> None:
        if self.status != "running":
            return
        ended = {a.status for a in self.agents}
        if self.cancelled.is_set():
            self.status = "cancelled"
        elif ended & {"failed"}:
            self.status = "failed"
        elif ended & {"stopped", "blocked"}:
            self.status = "stopped"
            self.note = self.note or next((a.note for a in self.agents if a.status == "stopped"), "")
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

    def start(self, run: MultiAgentRun, work: Awaitable[None]) -> None:
        if self.running(run.session.id):
            close = getattr(work, "close", None)
            if callable(close):
                close()  # it never began
            raise MultiAgentRefused("Agents are already at work in this chat. Cancel them first.")
        self.runs[run.session.id] = run

        async def guarded() -> None:
            try:
                await work
            except Exception as exc:
                _log.exception("A multi-agent run ended with an error")
                run.status, run.note = "failed", f"The run stopped because of an error in the app: {str(exc)[:200]}"
            finally:
                run._finish()

        self._tasks[run.session.id] = asyncio.create_task(guarded())

    async def close(self) -> None:
        for run in self.runs.values():
            run.cancel_all("The app was closed.")
        for task in self._tasks.values():
            task.cancel()
        for task in self._tasks.values():
            with suppress(asyncio.CancelledError, Exception):
                await task


def tasks_of_job(job: Any) -> list[AgentTask]:
    """The tasks of a long job that are ready now, for a parallel run. Uses the order of phase 8 where it is there."""
    ready = getattr(job, "ready_tasks", None)
    # A job whose tasks name no order goes one task after the other, so only its next task is free to start
    ordered = callable(ready) and bool(getattr(job, "has_dependencies", False))
    chosen = ready() if ordered else [t for t in job.tasks if not t.finished][:1]
    return [
        AgentTask(id=t.id, title=t.title[:200], details=t.details[:2_000], depends_on=list(getattr(t, "depends_on", []) or []))
        for t in chosen
    ]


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
