"""Routes of Multi-Agent Mode (0.9.4 phase 11): its settings, which only the user changes, and the runs of a chat."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import aclosing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.agent_policy import (
    SPEND_NOTE,
    WARNING_TEXT,
    WARNING_TITLE,
    MultiAgentRefused,
    change_settings,
    may_use_llm_agents,
)
from harnass.engine.agents import DEFAULT_SEQUENCE, AgentRuns, AgentState, AgentTask, MultiAgentRun, Role, tasks_of_job
from harnass.engine.job import SavedJob
from harnass.engine.loop import AgentLoop
from harnass.providers.base import BaseProviderAdapter
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.registry import Phase2ToolBundle, wire_code_loop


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


class ChangeMultiAgentRequest(BaseModel):
    """A change by the user in Settings. Turning the mode on needs `confirmation`: the warning, word for word."""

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

    goal: str = Field(min_length=1, max_length=20_000)
    mode: Literal["sequential", "parallel"] | None = None
    roles: list[Role] = Field(default_factory=lambda: list(DEFAULT_SEQUENCE), max_length=12)
    tasks: list[AgentTask] = Field(default_factory=list, max_length=12)
    from_job: bool = False  # parallel: the tasks of the chat's long job that are ready now


class AgentsStatus(BaseModel):
    """Whether this chat may use agents, and how its last run goes."""

    allowed: bool
    reason: str = ""
    running: bool = False
    run: dict[str, Any] | None = None


def settings_of(cfg: HarnessConfig) -> MultiAgentSettings:
    return MultiAgentSettings(**cfg.model_dump(include=set(MultiAgentSettings.model_fields)))


class LoopAgentRunner:
    """Runs an agent as a normal model session of its own, with the tools of Code mode and the chat's model."""

    def __init__(
        self,
        cfg: HarnessConfig,
        store: SessionStore,
        bundle: Phase2ToolBundle,
        get_adapter: Callable[[ProviderType], BaseProviderAdapter],
    ) -> None:
        self.cfg, self.store, self.bundle, self.get_adapter = cfg, store, bundle, get_adapter

    async def __call__(self, run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        parent = run.session
        child = await self.store.create_session(
            workspace_root=workspace,
            provider=parent.provider,
            active_model_id=parent.active_model_id,  # the chat's own model, never another one
            title=f"Agent {agent.number} ({agent.role}): {agent.title}"[:120],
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
        turn = loop.run_turn(session=child, user_text=prompt, cancel_event=agent.cancel)
        async with aclosing(turn) as events:
            async for event in events:
                if event.type == "done":
                    text = str(event.data.get("content", ""))
                elif event.type == "error":
                    error = str(event.data.get("message", ""))
        if error:
            raise RuntimeError(error)
        return text


def build_agents_router(
    cfg: HarnessConfig,
    store: SessionStore,
    runs: AgentRuns,
    runner: Callable[..., Any],
    is_busy: Callable[[str], bool],
) -> APIRouter:
    router = APIRouter()

    @router.get("/settings/multi-agent", response_model=MultiAgentSettings)
    async def get_multi_agent() -> MultiAgentSettings:
        return settings_of(cfg)

    # Only the Settings page of the app calls this. No tool of a model changes these settings
    @router.put("/settings/multi-agent", response_model=MultiAgentSettings)
    async def change_multi_agent(body: ChangeMultiAgentRequest) -> MultiAgentSettings:
        limits = body.model_dump(exclude={"enabled", "confirmation"}, exclude_none=True)
        try:
            change_settings(cfg, source="ui", enabled=body.enabled, confirmation=body.confirmation, limits=limits)
        except MultiAgentRefused as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        cfg.save_user_settings()
        return settings_of(cfg)

    @router.get("/sessions/{session_id}/agents", response_model=AgentsStatus)
    async def agents_status(session_id: str) -> AgentsStatus:
        session = await find_session(store, session_id)
        allowed, why = may_use_llm_agents(cfg, session)
        run = runs.get(session_id)
        return AgentsStatus(allowed=allowed, reason=why, running=runs.running(session_id), run=run.progress() if run else None)

    @router.post("/sessions/{session_id}/agents", response_model=AgentsStatus)
    async def start_agents(session_id: str, body: StartAgentsRequest) -> AgentsStatus:
        session = await find_session(store, session_id)
        if is_busy(session_id) or runs.running(session_id):
            raise HTTPException(status_code=409, detail="This chat is busy. Wait for it, or stop it first.")
        limits_mode = body.mode or cfg.multi_agent_mode
        try:
            run = MultiAgentRun(config=cfg, session=session, runner=runner, spent=_spent_of(store))
            run.limits.mode = limits_mode
            if limits_mode == "parallel":
                tasks = body.tasks or (_job_tasks(cfg, session.workspace_root, session_id) if body.from_job else [])
                run.check_tasks(tasks)
                runs.start(run, run.run_parallel(body.goal, tasks))
            else:
                if not body.roles:
                    raise MultiAgentRefused("A sequential run needs at least one role.")
                runs.start(run, run.run_sequential(body.goal, body.roles))
        except MultiAgentRefused as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return AgentsStatus(allowed=True, running=True, run=run.progress())

    @router.post("/sessions/{session_id}/agents/cancel", response_model=AgentsStatus)
    async def cancel_all(session_id: str) -> AgentsStatus:
        run = runs.get(session_id)
        if run is None:
            raise HTTPException(status_code=404, detail="No agents are at work in this chat.")
        run.cancel_all()
        return AgentsStatus(allowed=True, running=runs.running(session_id), run=run.progress())

    @router.post("/sessions/{session_id}/agents/{agent_id}/cancel", response_model=AgentsStatus)
    async def cancel_one(session_id: str, agent_id: str) -> AgentsStatus:
        run = runs.get(session_id)
        if run is None or not run.cancel(agent_id):
            raise HTTPException(status_code=404, detail="This agent is not at work.")
        return AgentsStatus(allowed=True, running=runs.running(session_id), run=run.progress())

    return router


def _spent_of(store: SessionStore) -> Callable[[str], Any]:
    async def spent(session_id: str) -> float:
        return sum((await store.cloud_spending(session_id=session_id)).costs.values())

    return spent


def _job_tasks(cfg: HarnessConfig, workspace_root: str, session_id: str) -> list[AgentTask]:
    saved = SavedJob.load(WorkspaceLayout(Path(workspace_root), cfg.global_config_dir), session_id)
    return tasks_of_job(saved.job) if saved else []
