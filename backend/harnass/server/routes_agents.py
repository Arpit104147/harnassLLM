"""Routes of Multi-Agent Mode (0.9.4 phase 11): its settings, which only the user changes, and the runs of a chat."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import aclosing, suppress
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.engine.agent_policy import (
    SPEND_NOTE,
    WARNING_TEXT,
    WARNING_TITLE,
    MultiAgentRefused,
    WindowKeys,
    change_settings,
    confirmed,
    may_use_llm_agents,
    seal,
)
from harnass.engine.agents import (
    DEFAULT_SEQUENCE,
    NO_PRICE,
    AgentRuns,
    AgentState,
    AgentTask,
    MultiAgentRun,
    Role,
    overlap,
    tasks_of_job,
)
from harnass.engine.agents_report import messages_of
from harnass.engine.job import SavedJob
from harnass.engine.loop import AgentLoop
from harnass.models import LoadedModelInfo, SessionInfo
from harnass.providers.base import BaseProviderAdapter, ProviderError
from harnass.providers.cloud import known
from harnass.server.live_turns import LiveTurns
from harnass.server.sessions import AgentWork, find_session, forget_agent, work_of_agents
from harnass.storage import ProjectGone, SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools import git_ops
from harnass.tools.registry import Phase2ToolBundle, wire_code_loop

_log = logging.getLogger(__name__)


class MultiAgentSettings(BaseModel):
    """The settings of Multi-Agent Mode, with the warning the user has to accept to turn it on."""

    multi_agent_enabled: bool
    multi_agent_confirmed: str
    multi_agent_mode: Literal["sequential", "parallel"]
    multi_agent_max_agents: int
    multi_agent_max_parallel: int
    multi_agent_max_tokens: int
    multi_agent_max_cost: float
    multi_agent_max_minutes: int
    warning_title: str = WARNING_TITLE
    warning_text: str = WARNING_TEXT
    spend_note: str = SPEND_NOTE
    note: str = ""  # what the user should know, such as that the mode is off again after the app was closed


class WindowKey(BaseModel):
    """What a window shows later, so that the app knows who asks. Empty when none is given any more."""

    key: str


class ChangeMultiAgentRequest(BaseModel):
    """A change by the user in Settings. Turning the mode on needs `confirmation`: the warning, word for word.

    Everything apart from turning it off needs the key of the window.
    """

    window_key: str = Field(default="", max_length=200)
    enabled: bool | None = None
    confirmation: str = Field(default="", max_length=1_000)
    multi_agent_mode: Literal["sequential", "parallel"] | None = None
    multi_agent_max_agents: int | None = Field(default=None, ge=1, le=12)
    multi_agent_max_parallel: int | None = Field(default=None, ge=1, le=6)
    multi_agent_max_tokens: int | None = Field(default=None, ge=1_000, le=100_000_000)
    multi_agent_max_cost: float | None = Field(default=None, ge=0.01, le=1_000.0)
    multi_agent_max_minutes: int | None = Field(default=None, ge=1, le=1_440)


class StartAgentsRequest(BaseModel):
    """What the agents of one run do. Without a mode, the one in Settings counts."""

    window_key: str = Field(default="", max_length=200)
    goal: str = Field(min_length=1, max_length=20_000)
    mode: Literal["sequential", "parallel"] | None = None
    roles: list[Role] = Field(default_factory=lambda: list(DEFAULT_SEQUENCE), max_length=12)
    tasks: list[AgentTask] = Field(default_factory=list, max_length=12)
    # Parallel: work on the tasks of the chat's long job that are ready now, and tick them there. With `tasks`, only on
    # these of them, each with the role, files and order that the user gave it
    from_job: bool = False


class AgentsStatus(BaseModel):
    """Whether this chat may use agents, and how its last run goes."""

    allowed: bool
    reason: str = ""
    running: bool = False
    run: dict[str, Any] | None = None
    price_note: str = ""  # said before the start, when the service does not tell its prices
    kept: list[AgentWork] = Field(default_factory=list)  # work of earlier agents that was not merged
    job_tasks: list[AgentTask] = Field(default_factory=list)  # of the chat's long job, those that `from_job` can take now


class DecideRequest(BaseModel):
    """What becomes of the work of an agent that was not merged. `keep` leaves its branch in the project."""

    keep: bool


_NOT_KEPT = "This computer has no password store that the app can use, so Multi-Agent Mode is off again after the app was closed."
_AT_WORK = "Agents are at work in this chat. Wait for them, or cancel them first."
_FOLDER_BUSY = "Agents of another chat are at work in this folder. Wait for them, or cancel them there."


def settings_of(cfg: HarnessConfig) -> MultiAgentSettings:
    found = MultiAgentSettings(**cfg.model_dump(include=set(MultiAgentSettings.model_fields)))
    if not confirmed(cfg):  # what a file says does not turn it on
        found.multi_agent_enabled, found.multi_agent_confirmed = False, ""
    elif not cfg.multi_agent_seal:
        found.note = _NOT_KEPT
    return found


class LoopAgentRunner:
    """Runs an agent as a normal model session of its own, with the tools of Code mode and the chat's model."""

    def __init__(
        self,
        cfg: HarnessConfig,
        store: SessionStore,
        bundle: Phase2ToolBundle,
        get_adapter: Callable[[ProviderType], BaseProviderAdapter],
        turns: LiveTurns,
    ) -> None:
        self.cfg, self.store, self.bundle, self.get_adapter, self.turns = cfg, store, bundle, get_adapter, turns

    async def __call__(self, run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        parent = run.session
        child = await self.store.create_session(
            workspace_root=workspace,
            provider=parent.provider,
            active_model_id=parent.active_model_id,  # the chat's own model, never another one
            title=f"Agent {agent.number} ({agent.role}): {agent.title}"[:120],
            web_enabled=parent.web_enabled and agent.role == "researcher",  # it looks for facts, where the chat may, too
            terminal_mode=parent.terminal_mode,
            reasoning_mode=parent.reasoning_mode,
            reasoning_level=parent.reasoning_level,
            worktree_branch=agent.branch,
            worktree_base_root=parent.workspace_root if agent.branch else "",
        )
        await self.store.set_parent_session(child.id, parent.id, agent_role=agent.role)  # its usage counts for the chat as well
        agent.session_id = child.id
        loop = AgentLoop(
            config=self.cfg,
            layout=WorkspaceLayout(workspace, self.cfg.global_config_dir),
            store=self.store,
            adapter=self.get_adapter(child.provider),
        )
        wire_code_loop(loop, lambda: child, self.bundle, self.store, cancel_event=agent.cancel, attach_tests=False)
        loop.adapter = run.adapter_for(agent, loop.adapter)  # every request within the budget, and counted
        text, error = "", ""

        def refuse() -> str:
            agent.refused += 1
            return "Refused: this needs a question to the user, and nobody can answer one for an agent. Go on without it, and say so at the end."

        self.turns.unattended[child.id] = refuse
        turn = loop.run_turn(session=child, user_text=prompt, cancel_event=agent.cancel)
        try:
            async with aclosing(turn) as events:
                async for event in events:
                    if event.type == "done":
                        text = str(event.data.get("content", ""))
                    elif event.type == "error":
                        error = str(event.data.get("message", ""))
        finally:
            self.turns.unattended.pop(child.id, None)
            if not agent.branch:  # it works in the project itself. In a worktree, Git says what it changed
                with suppress(OSError, ProjectGone):
                    steps = await asyncio.to_thread(self.bundle.for_workspace(workspace).snapshots.list_snapshots, child.id)
                    agent.changed = list(dict.fromkeys(_inside(workspace, step.target_path) for step in steps))
        if error:
            raise RuntimeError(error)
        return text


def build_agents_router(
    cfg: HarnessConfig,
    store: SessionStore,
    runs: AgentRuns,
    runner: LoopAgentRunner,
    turns: LiveTurns,
    keys: WindowKeys,
) -> APIRouter:
    router = APIRouter()

    async def folder_busy(session_id: str) -> str:
        """Why a message may not begin in a chat: agents of another one are at work in its folder."""
        session = await store.get_session(session_id) if runs.any_running else None
        if session is None or not _writes(session):
            return ""
        return _FOLDER_BUSY if runs.in_the_way(Path(session.workspace_root), session) else ""

    turns.why_not = folder_busy

    # The window asks for this when it opens. A program that a model starts comes too late for it
    @router.post("/settings/multi-agent/window", response_model=WindowKey)
    async def window_key() -> WindowKey:
        return WindowKey(key=keys.give())

    @router.get("/settings/multi-agent", response_model=MultiAgentSettings)
    async def get_multi_agent() -> MultiAgentSettings:
        return settings_of(cfg)

    # Only the Settings page of the app calls this. No tool of a model changes these settings
    @router.put("/settings/multi-agent", response_model=MultiAgentSettings)
    async def change_multi_agent(body: ChangeMultiAgentRequest) -> MultiAgentSettings:
        limits = body.model_dump(exclude={"enabled", "confirmation", "window_key"}, exclude_none=True)
        try:
            if body.enabled is not False or limits:
                keys.check(body.window_key)
            change_settings(cfg, source="ui", enabled=body.enabled, confirmation=body.confirmation, limits=limits)
        except MultiAgentRefused as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if body.enabled is False:
            runs.cancel_everything("Multi-Agent Mode was turned off.")
        await asyncio.to_thread(seal, cfg)
        cfg.save_user_settings()
        return settings_of(cfg)

    async def status_of(session_id: str) -> AgentsStatus:
        session = await find_session(store, session_id)
        allowed, why = may_use_llm_agents(cfg, session)
        run, running = runs.get(session_id), runs.running(session_id)
        facts = known(session.active_model_id)
        return AgentsStatus(
            allowed=allowed,
            reason=why,
            running=running,
            run=run.progress() if run else None,
            price_note=NO_PRICE if allowed and facts and not facts.price else "",
            kept=await work_of_agents(store, session_id, at_work=runs.running),
            job_tasks=_job_tasks(cfg, session) if allowed and not session.chat_only and not turns.is_running(session_id) else [],
        )

    @router.get("/sessions/{session_id}/agents", response_model=AgentsStatus)
    async def agents_status(session_id: str) -> AgentsStatus:
        return await status_of(session_id)

    @router.post("/sessions/{session_id}/agents", response_model=AgentsStatus)
    async def start_agents(session_id: str, body: StartAgentsRequest) -> AgentsStatus:
        session = await find_session(store, session_id)
        try:
            keys.check(body.window_key)
            run = MultiAgentRun(config=cfg, session=session, runner=runner, spent=_spent_of(store))
            if turns.is_running(session_id) or runs.running(session_id):
                raise HTTPException(status_code=409, detail="This chat is busy. Wait for it, or stop it first.")
            if session.chat_only:
                raise MultiAgentRefused("Agents work on the files of a project, so they need a chat in Code mode.")
            run.limits.mode = body.mode or cfg.multi_agent_mode
            tasks: list[AgentTask] = []
            at_the_end = [_put_result(cfg, store, run, body.goal)]
            if run.limits.mode == "parallel":
                tasks = _from_job(body.tasks, _job_tasks(cfg, session), run.limits.max_agents) if body.from_job else body.tasks
                run.check_tasks(tasks)
                run.check_roles([task.role for task in tasks])
                await run.check_project()
                if body.from_job:
                    at_the_end.insert(0, _tell_job(cfg, session, run, tasks))
            else:
                if not body.roles:
                    raise MultiAgentRefused("A sequential run needs at least one role.")
                run.check_roles(body.roles)
            run.model = await _facts_of(runner.get_adapter(session.provider), session.active_model_id)
            run.why_stop, run.on_gone = _why_stop(cfg, store, session_id), _branch_gone(store)
            run.on_end = _each_of(at_the_end)
            if await _another_writes(store, turns, run) or runs.in_the_way(run.place, session):
                raise HTTPException(status_code=409, detail="Another chat is at work in this folder. Wait for it, or stop it first.")
            work = run.run_parallel(body.goal, tasks) if tasks else run.run_sequential(body.goal, body.roles)
            await runs.start(run, work, turns.hold(session_id, _AT_WORK))
        except MultiAgentRefused as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return AgentsStatus(allowed=True, running=True, run=run.progress())

    @router.post("/sessions/{session_id}/agents/cancel", response_model=AgentsStatus)
    async def cancel_all(session_id: str) -> AgentsStatus:
        run = runs.get(session_id)
        if run is None:
            raise HTTPException(status_code=404, detail="No agents are at work in this chat.")
        run.cancel_all()
        return await status_of(session_id)

    @router.post("/sessions/{session_id}/agents/{agent_id}/cancel", response_model=AgentsStatus)
    async def cancel_one(session_id: str, agent_id: str) -> AgentsStatus:
        run = runs.get(session_id)
        if run is None or not run.cancel(agent_id):
            raise HTTPException(status_code=404, detail="This agent is not at work.")
        return await status_of(session_id)

    # ---------------------------------------------------------------- work that was not merged

    @router.get("/agents/kept", response_model=list[AgentWork])
    async def kept_work() -> list[AgentWork]:
        """What agents of all chats left on their branches, also those that a crash of the app ended."""
        return await work_of_agents(store, at_work=runs.running)

    @router.post("/agents/kept/{agent_session_id}", response_model=list[AgentWork])
    async def decide(agent_session_id: str, body: DecideRequest) -> list[AgentWork]:
        """Keep the branch and forget about it, or throw the work away."""
        work = next((w for w in await kept_work() if w.session_id == agent_session_id), None)
        if work is None:
            raise HTTPException(status_code=404, detail="There is no work of this agent to decide about.")
        root = Path(work.project)
        try:
            if body.keep:
                await git_ops.keep_branch(root, work.branch)
            else:
                await git_ops.discard_branch(root, work.branch)
        except git_ops.GitError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await forget_agent(cfg, store, agent_session_id)
        return await kept_work()

    return router


def _writes(session: SessionInfo) -> bool:
    return not session.chat_only and session.terminal_mode != TerminalMode.BASIC


async def _another_writes(store: SessionStore, turns: LiveTurns, run: MultiAgentRun) -> bool:
    """Whether another chat is just answering in the folder that the agents would change."""
    for other in list(turns.running):
        session = await store.get_session(other) if other != run.session.id else None
        if session and _writes(session) and overlap(run.place, run.session, Path(session.workspace_root), session):
            return True
    return False


async def _facts_of(adapter: BaseProviderAdapter, model_id: str) -> LoadedModelInfo | None:
    """What the service says of the model. Its price decides how much one request may cost."""
    if found := known(model_id):
        return found
    with suppress(ProviderError, TimeoutError):
        async with asyncio.timeout(20):
            return next((m for m in await adapter.list_models() if m.model_id == model_id), None)
    return None


def _why_stop(cfg: HarnessConfig, store: SessionStore, session_id: str) -> Callable[[], Any]:
    async def why() -> str:
        session = await store.get_session(session_id)
        if session is None:
            return "The chat was deleted."
        allowed, reason = may_use_llm_agents(cfg, session)
        return "" if allowed else reason

    return why


def _branch_gone(store: SessionStore) -> Callable[[str], Any]:
    async def gone(agent_session_id: str) -> None:
        with suppress(KeyError):  # deleted meanwhile
            await store.update_session_settings(agent_session_id, worktree_branch="", worktree_base_root="")

    return gone


def _spent_of(store: SessionStore) -> Callable[[str], Any]:
    async def spent(session_id: str) -> float:
        return sum((await store.cloud_spending(session_id=session_id)).costs.values())

    return spent


def _inside(workspace: Path, name: str) -> str:
    """A file as it is named in the project."""
    path = Path(name)
    top = workspace.resolve()
    return path.relative_to(top).as_posix() if path.is_relative_to(top) else name


def _put_result(cfg: HarnessConfig, store: SessionStore, run: MultiAgentRun, goal: str) -> Callable[[], Any]:
    """Put what came of the agents into their chat, for the user and for the chat's model."""

    async def put() -> None:
        session = await store.get_session(run.session.id)
        if session is None:
            return  # deleted meanwhile
        turn, said = await store.next_turn_index(session.id), messages_of(run, goal)
        for message in said:
            await store.append_message(session.id, message, turn)
        layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        for message in said:
            TranscriptLogger.append_message(layout.session_paths(session.id).transcript_path, turn, message)

    return put


def _each_of(steps: list[Callable[[], Any]]) -> Callable[[], Any]:
    """Do one after the other. What goes wrong in one does not keep the others from being done."""

    async def all_of_them() -> None:
        for step in steps:
            try:
                await step()
            except Exception:
                _log.exception("The result of a multi-agent run could not be written back")

    return all_of_them


def _job_tasks(cfg: HarnessConfig, session: SessionInfo) -> list[AgentTask]:
    """The tasks of the chat's long job that are ready now."""
    saved = SavedJob.load(WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir), session.id)
    return tasks_of_job(saved.job) if saved else []


def _from_job(chosen: list[AgentTask], ready: list[AgentTask], most: int) -> list[AgentTask]:
    """What the agents take from the job: the first ones that fit, or those the user chose. What to do comes from the job."""
    if not chosen:
        return ready[:most]
    of_job = {task.id: task for task in ready}
    if any(task.id not in of_job for task in chosen):
        raise HTTPException(status_code=409, detail="The long job has changed meanwhile. Look at its tasks again.")
    return [task.model_copy(update={"title": of_job[task.id].title, "details": of_job[task.id].details}) for task in chosen]


def _tell_job(cfg: HarnessConfig, session: SessionInfo, run: MultiAgentRun, tasks: list[AgentTask]) -> Callable[[], Any]:
    """Tick the tasks of the long job that the agents have done, so that the job does not do them again."""

    async def tell() -> None:
        layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        saved = SavedJob.load(layout, session.id)
        finish = getattr(saved.job, "finish_from_outside", None) if saved else None
        if saved is None or finish is None:
            return
        for task, agent in zip(tasks, run.agents, strict=False):
            # Work that stays on a branch is not in the project, so its task is still open
            if agent.status in ("merged", "done") and not agent.branch:
                finish(task.id, agent.note or "Done by an agent.")
        saved.save(layout)

    return tell
