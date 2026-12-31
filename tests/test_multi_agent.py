"""Multi-Agent Mode (0.9.4 phase 11): only for cloud models, only after the user's confirmation, within its budget."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import agent_policy, agents_report, archive, compress
from harnass.engine.agent_policy import (
    WARNING_TEXT,
    WARNING_TITLE,
    MultiAgentRefused,
    change_settings,
    may_use_llm_agents,
)
from harnass.engine.agents import AgentBudget, AgentLimits, AgentState, AgentTask, BudgetStop, MultiAgentRun
from harnass.engine.analytics import build_analytics
from harnass.engine.explore import ExploreResult
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import estimate_tokens
from harnass.engine.tool_schemas import build_tool_schemas
from harnass.models import AGENTS_GOAL, AGENTS_RESULT, CloudUse, LoadedModelInfo, ModelPrice, SessionInfo, ToolCall
from harnass.permissions.protected import is_sensitive_path
from harnass.providers import cloud
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.providers.cloud_services import BY_ID
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import git_ops, registry
from harnass.tools.registry import attach_phase2_tools, build_phase2_bundle
from tests.fakes.jobs import SILENT, ScriptedModel, call, edit

CLOUD = "cloud/openai/gpt-5"
WARNING = f"{WARNING_TITLE} {WARNING_TEXT}"
PASSWORD = {"Authorization": "Bearer t"}


def session(tmp_path: Path, provider: ProviderType = ProviderType.OPENAI_COMPAT, model: str = CLOUD) -> SessionInfo:
    return SessionInfo(id="s_main", workspace_root=str(tmp_path), title="t", provider=provider, active_model_id=model)


def turned_on(tmp_path: Path, **limits: object) -> HarnessConfig:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", auto_index_graph=False)
    change_settings(config, source="ui", enabled=True, confirmation=WARNING, limits=limits)
    return config


class FakeCloud(BaseProviderAdapter):
    """A cloud model that answers with text, can hold a request open, and books a price per request."""

    def __init__(self, spending: dict[str, float] | None = None, price: float = 0.0) -> None:
        self.requests: list[ProviderRequest] = []
        self.hold: asyncio.Event | None = None
        self.held = asyncio.Event()
        self.spending, self.price = spending if spending is not None else {}, price

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        if self.hold is not None:
            self.held.set()
            waits = [asyncio.ensure_future(self.hold.wait())]
            if cancel_event is not None:
                waits.append(asyncio.ensure_future(cancel_event.wait()))
            _, pending = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
        try:
            yield ProviderStreamChunk(content_delta="ok", prompt_tokens=100, completion_tokens=20)
        finally:  # as the real adapter, the price is booked when the answer ends
            self.spending[request.session_id] = self.spending.get(request.session_id, 0.0) + self.price


async def ask(adapter: BaseProviderAdapter, agent: AgentState, model: str = CLOUD) -> str:
    request = ProviderRequest(model_id=model, messages=[{"role": "user", "content": "hi"}], max_tokens=100, session_id=agent.session_id)
    return "".join([chunk.content_delta async for chunk in adapter.stream_chat(request)])


def spent_from(spending: dict[str, float]):
    async def spent(session_id: str) -> float:
        return spending.get(session_id, 0.0)

    return spent


def answer_runner(adapter: BaseProviderAdapter, asks: int = 1):
    """An agent that asks the model `asks` times and says what it did."""

    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        agent.session_id = agent.session_id or f"child-{agent.number}"
        budgeted = run.adapter_for(agent, adapter)
        for _ in range(asks):
            await ask(budgeted, agent)
        return f"{agent.role} did it."

    return runner


# ---------------------------------------------------------------------- who may turn it on, and for which model


def test_it_is_off_by_default_and_needs_a_cloud_model(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global")
    assert (config.multi_agent_enabled, config.multi_agent_confirmed) == (False, "")
    allowed, why = may_use_llm_agents(config, session(tmp_path))
    assert not allowed and "off" in why
    with pytest.raises(MultiAgentRefused):
        MultiAgentRun(config=config, session=session(tmp_path), runner=answer_runner(FakeCloud()), spent=spent_from({}))
    assert may_use_llm_agents(turned_on(tmp_path), session(tmp_path)) == (True, "")


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        (ProviderType.LM_STUDIO, CLOUD),  # a name alone does not make a model one at a service
        (ProviderType.LLAMA_CPP, "qwen3-8b"),
        (ProviderType.UNSLOTH_STUDIO, "gemma-4"),
        (ProviderType.OPENAI_COMPAT, "qwen3-8b"),  # the user's own server
        (ProviderType.OPENAI_COMPAT, "cloud/own/qwen3-8b"),
    ],
)
def test_a_local_model_is_refused_even_with_the_settings_forced_on(tmp_path: Path, provider: ProviderType, model: str) -> None:
    config = turned_on(tmp_path)
    config.multi_agent_enabled, config.multi_agent_confirmed = True, "2026-12-31T10:00:00+00:00"
    local = session(tmp_path, provider, model)
    allowed, why = may_use_llm_agents(config, local)
    assert not allowed and "cloud" in why
    with pytest.raises(MultiAgentRefused):
        MultiAgentRun(config=config, session=local, runner=answer_runner(FakeCloud()), spent=spent_from({}))


def test_settings_forced_on_without_a_confirmation_do_not_count(tmp_path: Path) -> None:
    (tmp_path / ".global").mkdir()
    (tmp_path / ".global" / "settings.json").write_text(json.dumps({"multi_agent_enabled": True}), encoding="utf-8")
    config = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=tmp_path / ".global")
    assert config.multi_agent_enabled
    assert may_use_llm_agents(config, session(tmp_path))[0] is False


@pytest.mark.parametrize("source", ["model", "tool", "command"])
def test_a_model_cannot_turn_it_on(tmp_path: Path, source: str) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "local-harness")
    with pytest.raises(MultiAgentRefused):
        change_settings(config, source=source, enabled=True, confirmation=WARNING)  # type: ignore[arg-type]
    with pytest.raises(MultiAgentRefused):
        change_settings(config, source=source, limits={"multi_agent_max_tokens": 10_000_000})  # type: ignore[arg-type]
    assert (config.multi_agent_enabled, config.multi_agent_max_tokens) == (False, 200_000)
    # No tool offers it, and the file with the settings is one that tools and commands may not touch
    every_tool = build_tool_schemas(web_enabled=True, has_map=True, shell_enabled=True, data_enabled=True, servers_enabled=True, explore_enabled=True, browser_enabled=True)
    assert "multi_agent" not in json.dumps(every_tool)
    assert is_sensitive_path(config.settings_json_path)


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[tuple[httpx.AsyncClient, HarnessConfig, ScriptedModel]]:
    (tmp_path / "repo").mkdir()
    config = HarnessConfig(workspace_root=tmp_path / "repo", global_config_dir=tmp_path / ".global", auto_index_graph=False, second_look=False)
    model = ScriptedModel()
    server = create_app(config, adapter_overrides={ProviderType.OPENAI_COMPAT: model, ProviderType.LM_STUDIO: model}, auth_token="t")
    async with server.router.lifespan_context(server):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://test", timeout=60, headers=PASSWORD) as http:
            yield http, config, model


async def window_of(http: httpx.AsyncClient) -> str:
    """What the window of the app does when it opens: it asks for the key that shows later who asks."""
    return (await http.post("/settings/multi-agent/window")).json()["key"]


async def test_only_the_settings_route_with_the_exact_warning_turns_it_on(app) -> None:
    http, config, _ = app
    key = await window_of(http)
    # The general settings route refuses it, as a command of a model would use it
    refused = await http.patch("/settings", json={"multi_agent_enabled": True, "multi_agent_confirmed": "2026-12-31T10:00:00"})
    assert refused.status_code == 403 and not config.multi_agent_enabled
    for body in ({"enabled": True}, {"enabled": True, "confirmation": WARNING_TITLE}, {"enabled": True, "confirmation": "I accept"}):
        answer = await http.put("/settings/multi-agent", json=body | {"window_key": key})
        assert answer.status_code == 403, body
    assert not config.multi_agent_enabled and not config.multi_agent_confirmed

    shown = (await http.get("/settings/multi-agent")).json()
    assert (shown["warning_title"], shown["warning_text"]) == (WARNING_TITLE, WARNING_TEXT)
    turned = (await http.put("/settings/multi-agent", json={"window_key": key, "enabled": True, "confirmation": WARNING, "multi_agent_max_agents": 3})).json()
    assert turned["multi_agent_enabled"] and turned["multi_agent_confirmed"] and turned["multi_agent_max_agents"] == 3
    saved = json.loads(config.settings_json_path.read_text(encoding="utf-8"))
    assert saved["multi_agent_enabled"] is True and saved["multi_agent_confirmed"] == turned["multi_agent_confirmed"]

    off = (await http.put("/settings/multi-agent", json={"enabled": False})).json()
    assert (off["multi_agent_enabled"], off["multi_agent_confirmed"]) == (False, "")


async def test_a_local_chat_cannot_start_agents_and_a_cloud_chat_runs_them_in_turn(app) -> None:
    http, config, model = app
    key = await window_of(http)
    await http.put("/settings/multi-agent", json={"window_key": key, "enabled": True, "confirmation": WARNING})
    base = {"workspace_root": str(config.workspace_root), "terminal_mode": "accept_edits"}
    local = (await http.post("/sessions", json={**base, "provider": "lmstudio", "active_model_id": "qwen3-8b"})).json()["id"]
    refused = await http.post(f"/sessions/{local}/agents", json={"window_key": key, "goal": "Build it"})
    assert refused.status_code == 403 and "cloud" in refused.json()["detail"]
    assert (await http.get(f"/sessions/{local}/agents")).json()["allowed"] is False

    cloud = (await http.post("/sessions", json={**base, "provider": "openai_compat", "active_model_id": CLOUD})).json()["id"]
    model.script += ["The plan: one file.", "Made the file."]
    started = await http.post(f"/sessions/{cloud}/agents", json={"window_key": key, "goal": "Build it", "roles": ["architect", "developer"]})
    assert started.status_code == 200, started.text
    for _ in range(200):
        status = (await http.get(f"/sessions/{cloud}/agents")).json()
        if not status["running"]:
            break
        await asyncio.sleep(0.05)
    run = status["run"]
    assert run["status"] == "done", run
    assert [(a["role"], a["status"]) for a in run["agents"]] == [("architect", "done"), ("developer", "done")]
    assert {r.model_id for r in model.requests} == {CLOUD}  # never another model
    assert "architect" in model.requests[0].messages[-1]["content"]
    assert "Handoff from the architect" in model.requests[1].messages[-1]["content"]
    assert run["spend_note"] == "estimated; the provider may bill slightly more"
    # Each agent is a session of its own, tied to the chat, which counts its usage. The list of chats does not show it
    agents = [(await http.get(f"/sessions/{a['session_id']}")).json() for a in run["agents"]]
    assert {a["parent_session_id"] for a in agents} == {cloud} and {a["active_model_id"] for a in agents} == {CLOUD}
    assert {s["id"] for s in (await http.get("/sessions")).json()} == {local, cloud}


# ---------------------------------------------------------------------- budgets


def test_the_budget_counts_requests_that_are_still_running() -> None:
    budget = AgentBudget(AgentLimits(max_tokens=1_000, max_cost=1.0))
    first = budget.open(600)
    with pytest.raises(BudgetStop, match="still running"):
        budget.open(600)
    budget.close(first, 300, 0.0)
    budget.open(600)
    assert budget.in_flight == 1 and budget.used_tokens == 300


def test_the_budget_stops_at_the_time_and_spending_limits() -> None:
    now = [0.0]
    budget = AgentBudget(AgentLimits(max_minutes=1, max_tokens=100_000, max_cost=0.5), clock=lambda: now[0])
    budget.close(budget.open(100), 1_000, 0.45)
    # 0.45 for 1,000 tokens: another 200 would pass 0.5, as far as one can tell
    with pytest.raises(BudgetStop, match="estimated"):
        budget.open(200)
    now[0] = 61.0
    assert "time limit" in budget.why_not(1)


async def test_a_request_waits_while_another_one_holds_the_rest_of_the_budget(tmp_path: Path) -> None:
    spending: dict[str, float] = {}
    model = FakeCloud(spending, price=0.01)
    run = MultiAgentRun(
        config=turned_on(tmp_path), session=session(tmp_path), runner=answer_runner(model), spent=spent_from(spending),
        limits=AgentLimits(max_tokens=150),
    )
    one, two = run.add_agent("developer", "a"), run.add_agent("tester", "b")
    one.session_id, two.session_id = "child-1", "child-2"
    model.hold = asyncio.Event()
    first = asyncio.create_task(ask(run.adapter_for(one, model), one))
    await model.held.wait()
    assert run.progress()["in_flight"] == 1
    second = asyncio.create_task(ask(run.adapter_for(two, model), two))
    await asyncio.sleep(0.05)
    assert not second.done() and len(model.requests) == 1
    model.hold.set()
    assert await first == "ok"
    with pytest.raises(BudgetStop, match="has 30 left"):  # the first one took 120 of 150
        await second
    assert (one.tokens, one.cost, one.requests, run.budget.used_tokens) == (120, 0.01, 1, 120)
    assert len(model.requests) == 1  # the refused one never reached the model


async def test_an_agent_never_asks_another_model(tmp_path: Path) -> None:
    run = MultiAgentRun(config=turned_on(tmp_path), session=session(tmp_path), runner=answer_runner(FakeCloud()), spent=spent_from({}))
    agent = run.add_agent("developer", "a")
    model = FakeCloud()
    with pytest.raises(BudgetStop, match="model of this chat"):
        await ask(run.adapter_for(agent, model), agent, model="cloud/openai/gpt-5-pro")
    assert model.requests == []


async def test_a_run_stops_when_the_budget_is_used_up(tmp_path: Path) -> None:
    model = FakeCloud()
    run = MultiAgentRun(
        config=turned_on(tmp_path), session=session(tmp_path), runner=answer_runner(model, asks=2), spent=spent_from({}),
        limits=AgentLimits(max_tokens=300, max_agents=4),
    )
    await run.run_sequential("Build it", ["architect", "developer", "reviewer"])
    assert [a.status for a in run.agents] == ["done", "stopped", "stopped"]
    assert run.status == "stopped" and "token budget" in run.agents[1].note
    assert run.budget.used_tokens == 240 and run.budget.in_flight == 0


# ---------------------------------------------------------------------- cancelling


def waiting_runner(started: dict[int, asyncio.Event]):
    """An agent that works until it is cancelled, or until its event is set."""

    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        started.setdefault(agent.number, asyncio.Event()).set()
        await agent.cancel.wait()
        raise BudgetStop("This agent was cancelled.")

    return runner


async def test_cancel_one_agent_and_then_all(tmp_path: Path) -> None:
    started: dict[int, asyncio.Event] = {}
    run = MultiAgentRun(config=turned_on(tmp_path), session=session(tmp_path), runner=waiting_runner(started), spent=spent_from({}))
    work = asyncio.create_task(run.run_sequential("Build it", ["architect", "developer", "tester"]))
    await asyncio.wait_for(started.setdefault(1, asyncio.Event()).wait(), 5)
    assert run.cancel(run.agents[0].id)
    await asyncio.wait_for(work, 5)
    assert [a.status for a in run.agents] == ["cancelled", "stopped", "stopped"]

    again = MultiAgentRun(config=turned_on(tmp_path), session=session(tmp_path), runner=waiting_runner({}), spent=spent_from({}))
    work = asyncio.create_task(again.run_sequential("Build it", ["architect", "developer"]))
    await asyncio.sleep(0.05)
    again.cancel_all()
    await asyncio.wait_for(work, 5)
    assert again.status == "cancelled"
    assert {a.status for a in again.agents} <= {"cancelled", "stopped"}
    assert not again.cancel(again.agents[0].id)  # an agent that has ended cannot be cancelled again


async def test_cancelling_a_request_in_flight_frees_its_budget(tmp_path: Path) -> None:
    model = FakeCloud()
    model.hold = asyncio.Event()  # never set: only the cancel ends the request
    run = MultiAgentRun(config=turned_on(tmp_path), session=session(tmp_path), runner=answer_runner(model), spent=spent_from({}))
    work = asyncio.create_task(run.run_sequential("Build it", ["developer"]))
    await asyncio.wait_for(model.held.wait(), 5)
    assert run.budget.in_flight == 1
    run.cancel_all()
    await asyncio.wait_for(work, 5)
    assert run.budget.in_flight == 0 and run.agents[0].status == "cancelled"


# ---------------------------------------------------------------------- the Explore helper


@pytest.mark.parametrize(("provider", "model", "on", "asks_model"), [
    (ProviderType.LM_STUDIO, "qwen3-8b", True, False),
    (ProviderType.OPENAI_COMPAT, "qwen3-8b", True, False),
    (ProviderType.OPENAI_COMPAT, CLOUD, False, False),
    (ProviderType.OPENAI_COMPAT, CLOUD, True, True),
])  # fmt: skip
async def test_explore_asks_the_model_only_for_a_cloud_model_in_multi_agent_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: ProviderType, model: str, on: bool, asks_model: bool
) -> None:
    config = turned_on(tmp_path) if on else HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", auto_index_graph=False)
    asked: list[str] = []

    async def with_model(*_args, **kwargs) -> ExploreResult:
        asked.append(kwargs["question"])
        return ExploreResult(output="calc.py:1")

    monkeypatch.setattr(registry, "run_explore", with_model)
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    try:
        chat = await store.create_session(workspace_root=tmp_path, provider=provider, active_model_id=model)
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=FakeCloud())
        attach_phase2_tools(loop, chat, build_phase2_bundle(config, layout, store=store), store)
        result = await loop.tool_handlers["explore"](ToolCall(id="c", name="explore", arguments={"question": "Where is add?"}))
    finally:
        await store.close()
    assert asked == (["Where is add?"] if asks_model else [])
    if asks_model:
        assert result.ok and result.output == "calc.py:1"


# ---------------------------------------------------------------------- parallel agents in their own worktrees


def git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *who, *args], cwd=folder, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "core.autocrlf", "false")  # or the files count as changed where Git's own settings are left out
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@localhost")
    (root / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (root / ".gitignore").write_text(".harness/\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "first")
    return root


def writing_runner(writes: dict[str, dict[str, str]]):
    """Each agent writes its files into its own worktree, by the title of its task."""

    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        assert workspace != run.workspace and agent.branch.startswith("harnass/")
        for name, text in writes[agent.title].items():
            (workspace / name).parent.mkdir(parents=True, exist_ok=True)
            (workspace / name).write_text(text, encoding="utf-8")
        (workspace / ".harness").mkdir(exist_ok=True)
        (workspace / ".harness" / "notes.json").write_text("{}", encoding="utf-8")  # the app's own, never merged
        return "Done."

    return runner


def parallel(repo: Path, writes: dict[str, dict[str, str]]) -> MultiAgentRun:
    return MultiAgentRun(
        config=turned_on(repo), session=session(repo), runner=writing_runner(writes), spent=spent_from({}),
        workspace=repo, limits=AgentLimits(mode="parallel", max_parallel=2),
    )


async def test_parallel_agents_without_conflicts_are_merged(repo: Path) -> None:
    run = parallel(repo, {"ui": {"ui/page.txt": "page\n"}, "api": {"api/server.txt": "server\n"}})
    tasks = [AgentTask(title="ui", files=["ui"]), AgentTask(title="api", files=["api/server.txt"])]
    await run.run_parallel("Build it", tasks)
    assert run.status == "done", run.note
    assert [(a.status, a.changed) for a in run.agents] == [("merged", ["ui/page.txt"]), ("merged", ["api/server.txt"])]
    assert (repo / "ui" / "page.txt").is_file() and (repo / "api" / "server.txt").is_file()
    assert "notes.json" not in git(repo, "log", "--name-only", "--format=")
    assert not (repo / ".harness" / "worktrees").exists() or not any((repo / ".harness" / "worktrees").iterdir())
    assert git(repo, "branch", "--format=%(refname:short)").split() == ["main"]


async def test_two_agents_changing_the_same_file_stop_before_anything_is_merged(repo: Path) -> None:
    run = parallel(repo, {"first": {"a.txt": "one\nTWO\nthree\n"}, "second": {"a.txt": "one\n2\nthree\n"}})
    await run.run_parallel("Build it", [AgentTask(title="first"), AgentTask(title="second")])
    assert run.status == "conflict" and "Nothing was merged" in run.note
    assert [a.status for a in run.agents] == ["conflict", "conflict"]
    assert "a.txt" in run.agents[0].note
    assert (repo / "a.txt").read_text(encoding="utf-8") == "one\ntwo\nthree\n"
    assert all(Path(a.worktree).is_dir() for a in run.agents)  # the work is kept for the user


async def test_an_agent_that_changes_files_it_does_not_own_is_a_conflict(repo: Path) -> None:
    run = parallel(repo, {"ui": {"ui/page.txt": "page\n", "a.txt": "changed\n"}})
    await run.run_parallel("Build it", [AgentTask(title="ui", files=["ui"])])
    assert run.status == "conflict" and "not its own: a.txt" in run.agents[0].note
    assert (repo / "a.txt").read_text(encoding="utf-8") == "one\ntwo\nthree\n"


async def test_git_conflicts_with_the_project_are_found_before_a_merge(repo: Path) -> None:
    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        (workspace / "a.txt").write_text("one\nagent\nthree\n", encoding="utf-8")
        # Meanwhile the user changes the same line in the project, and commits it
        (repo / "a.txt").write_text("one\nuser\nthree\n", encoding="utf-8")
        git(repo, "commit", "-q", "-am", "mine")
        return "Done."

    run = MultiAgentRun(config=turned_on(repo), session=session(repo), runner=runner, spent=spent_from({}), workspace=repo,
                        limits=AgentLimits(mode="parallel"))  # fmt: skip
    await run.run_parallel("Build it", [AgentTask(title="one")])
    assert run.status == "conflict" and "Git sees a conflict in a.txt" in run.agents[0].note
    assert (repo / "a.txt").read_text(encoding="utf-8") == "one\nuser\nthree\n"
    assert git(repo, "status", "--porcelain", "--untracked-files=no") == ""


async def test_tasks_wait_for_the_ones_they_depend_on_and_circles_are_refused(repo: Path) -> None:
    order: list[str] = []

    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        order.append(agent.title)
        if agent.title == "broken":
            raise RuntimeError("The model server went away.")
        return "Done."

    run = MultiAgentRun(config=turned_on(repo), session=session(repo), runner=runner, spent=spent_from({}), workspace=repo,
                        limits=AgentLimits(mode="parallel", max_parallel=3, max_agents=6))  # fmt: skip
    tasks = [AgentTask(title="after", depends_on=["first"]), AgentTask(title="first"), AgentTask(title="broken"),
             AgentTask(title="never", depends_on=["broken"])]  # fmt: skip
    await run.run_parallel("Build it", tasks)
    assert order.index("first") < order.index("after") and "never" not in order
    assert {a.title: a.status for a in run.agents} == {"after": "done", "first": "done", "broken": "failed", "never": "blocked"}
    with pytest.raises(MultiAgentRefused, match="circle"):
        run.check_tasks([AgentTask(title="x", depends_on=["y"]), AgentTask(title="y", depends_on=["x"])])


def test_a_parallel_run_takes_the_ready_tasks_of_a_long_job() -> None:
    from harnass.engine.agents import tasks_of_job
    from harnass.engine.job import Job, JobTask

    job = Job(session_id="s", goal="g", tasks=[JobTask(title="done", status="done"), JobTask(title="next"), JobTask(title="later")])
    assert [t.title for t in tasks_of_job(job)] == ["next"]  # without an order of tasks, only the next one

    first = job.tasks[0]
    ordered = Job(session_id="s", goal="g", tasks=[first, JobTask(title="next"), JobTask(title="later", depends_on=[first.id])])
    assert [t.title for t in tasks_of_job(ordered)] == ["next", "later"]


# ---------------------------------------------------------------------- through the app: a real repository, and a model with a price


class PricedModel(BaseProviderAdapter):
    """A model at a service. It answers by its messages, and what it takes is booked as the real adapter does it."""

    def __init__(self, act: Callable[[ProviderRequest], object], price: ModelPrice | None = ModelPrice(read=10, write=50)) -> None:
        self.act, self.price = act, price
        self.read, self.write = 1_000, 100  # what each request takes
        self.requests: list[ProviderRequest] = []
        self.live = self.most_live = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id=CLOUD, provider=ProviderType.OPENAI_COMPAT, price=self.price, reasoning_levels=[])]

    async def health_check(self) -> bool:
        return True

    def is_away(self, model_id: str) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        self.live += 1
        self.most_live = max(self.most_live, self.live)
        try:
            step = self.act(request)
            if step is SILENT:
                await asyncio.sleep(3600)
            if inspect.isawaitable(step):
                step = await step
            chunk = step if isinstance(step, ProviderStreamChunk) else ProviderStreamChunk(content_delta=str(step))
            yield replace(chunk, prompt_tokens=self.read, completion_tokens=self.write)
        finally:
            self.live -= 1
            cost = self.price.cost(self.read, 0, self.write) if self.price else 0.0
            assert self.on_use
            await self.on_use(CloudUse(session_id=request.session_id or request.chat_id, model_id=request.model_id, read_tokens=self.read,
                                       written_tokens=self.write, currency="USD" if self.price else "", cost=cost))  # fmt: skip


def seen(request: ProviderRequest) -> str:
    return json.dumps(request.messages)


def task_of(request: ProviderRequest) -> str:
    """The title of the task that the agent of this request works on, or its role in a sequential run."""
    text = seen(request)
    found = re.search(r"Your task: (\w+)", text) or re.search(r"You are the (\w+)", text)
    assert found
    return found[1]


def steps_done(request: ProviderRequest) -> int:
    return sum(m["role"] == "tool" for m in request.messages)


def writes(files: dict[str, dict[str, str]]) -> Callable[[ProviderRequest], object]:
    """Each agent writes its files, one in each step, and is done."""

    def act(request: ProviderRequest) -> object:
        mine = list(files.get(task_of(request), {}).items())
        done = steps_done(request)
        return edit(*mine[done]) if done < len(mine) else "Done."

    return act


class App:
    """The app with one chat of a cloud model in a real repository, and the key that its window got."""

    def __init__(self, root: Path, model: PricedModel, home: Path, *, name: bool = True, project: str = "") -> None:
        self.root, self.model = root, model
        self.config = HarnessConfig(
            workspace_root=root / project, global_config_dir=home, auto_index_graph=False, second_look=False, test_after_answer=False
        )
        self.server = create_app(self.config, adapter_overrides=dict.fromkeys((ProviderType.OPENAI_COMPAT, ProviderType.LM_STUDIO), model), auth_token="t")
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.server), base_url="http://test", timeout=60, headers=PASSWORD)
        self.id = self.key = ""

    async def __aenter__(self) -> App:
        self._life = self.server.router.lifespan_context(self.server)
        await self._life.__aenter__()
        self.key = await window_of(self.http)
        return self

    async def __aexit__(self, *problem: object) -> None:
        await self.http.aclose()
        await self._life.__aexit__(*problem)

    async def on(self, mode: str = "parallel", **limits: object) -> None:
        body = {"window_key": self.key, "enabled": True, "confirmation": WARNING, "multi_agent_mode": mode, **limits}
        answer = await self.http.put("/settings/multi-agent", json=body)
        assert answer.status_code == 200, answer.text

    async def chat(self, **more: object) -> str:
        body = {"workspace_root": str(self.config.workspace_root), "provider": "openai_compat", "active_model_id": CLOUD, "terminal_mode": "accept_edits"}
        self.id = (await self.http.post("/sessions", json=body | more)).json()["id"]
        return self.id

    async def start(self, **body: object) -> httpx.Response:
        return await self.http.post(f"/sessions/{self.id}/agents", json={"window_key": self.key, "goal": "Build it", **body})

    async def status(self) -> dict:
        return (await self.http.get(f"/sessions/{self.id}/agents")).json()

    async def end(self) -> dict:
        """Wait until the agents are done, and return the run."""
        async with asyncio.timeout(30):
            while (status := await self.status())["running"]:
                await asyncio.sleep(0.02)
        return status["run"]

    async def until(self, there: Callable[[], bool]) -> None:
        async with asyncio.timeout(20):
            while not there():
                await asyncio.sleep(0.02)

    def branches(self) -> list[str]:
        return [b for b in git(self.root, "branch", "--format=%(refname:short)").split() if b != "main"]


def tasks(*titles: str, **more: object) -> list[dict]:
    return [{"title": title, **more} for title in titles]


async def test_a_finished_run_is_merged_and_counts_for_its_chat(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(writes({"one": {"one.py": "ONE = 1\n"}, "two": {"two.py": "TWO = 2\n"}}))
    async with App(repo, model, tmp_path / "home") as app:
        await app.on()
        await app.chat()
        assert (await app.start(tasks=tasks("one", "two"))).status_code == 200
        run = await app.end()
        assert (run["status"], [a["status"] for a in run["agents"]]) == ("done", ["merged", "merged"]), run
        assert (repo / "one.py").is_file() and (repo / "two.py").is_file() and not app.branches()
        # What the agents cost is part of what the chat cost, and the list of chats and projects does not show them
        assert (await app.http.get("/cloud/use", params={"session_id": app.id})).json()["chat"]["costs"] == {"USD": pytest.approx(run["used_cost"])}
        assert run["used_cost"] == pytest.approx(0.015 * len(model.requests)) and run["price_note"] == ""
        assert [s["id"] for s in (await app.http.get("/sessions")).json()] == [app.id]
        assert (await app.http.get("/workspaces")).json()["workspaces"] == [str(repo.resolve())]


# ------------------------------------------------ only the user turns it on


async def test_a_program_that_knows_the_password_cannot_turn_it_on_or_start_agents(repo: Path, tmp_path: Path) -> None:
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        assert app.key and await window_of(app.http) not in ("", app.key)  # the page was loaded again before anything ran
        await app.chat()
        # From here on, a test that a model has written can be running. It gets no key any more
        assert await window_of(app.http) == ""
        ask = {"enabled": True, "confirmation": WARNING, "multi_agent_max_cost": 1_000}
        for key in ({}, {"window_key": ""}, {"window_key": "guessed"}):
            answer = await app.http.put("/settings/multi-agent", json=ask | key)
            assert answer.status_code == 403 and "start it again" in answer.json()["detail"], answer.text
        assert not app.config.multi_agent_enabled and app.config.multi_agent_max_cost == 1.0
        await app.on("sequential")  # the window that had opened before still can
        assert (await app.http.put("/settings/multi-agent", json={"multi_agent_max_cost": 1_000})).status_code == 403
        assert (await app.http.post(f"/sessions/{app.id}/agents", json={"goal": "Spend it"})).status_code == 403
        off = await app.http.put("/settings/multi-agent", json={"enabled": False})  # that never needs a key
        assert off.status_code == 200 and not off.json()["multi_agent_enabled"]


async def test_a_server_without_a_password_never_has_it(tmp_path: Path) -> None:
    config = turned_on(tmp_path)
    server = create_app(config)
    async with server.router.lifespan_context(server):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://test") as http:
            assert (await http.get("/settings/multi-agent")).json()["multi_agent_enabled"] is False
            assert not may_use_llm_agents(config, session(tmp_path))[0]
            key = await window_of(http)
            answer = await http.put("/settings/multi-agent", json={"window_key": key, "enabled": True, "confirmation": WARNING})
            assert key == "" and answer.status_code == 403 and "--no-auth" in answer.json()["detail"]


class SystemStore:
    """The password store of the system, in the memory of the test."""

    keys: ClassVar[dict[str, str]] = {}

    def __init__(self, _folder: str) -> None:
        pass

    def get(self, names: list[str]) -> dict[str, str]:
        return {name: self.keys[name] for name in names if name in self.keys}

    def put(self, keys: dict[str, str]) -> set[str]:
        self.keys.update(keys)
        return set(keys)


def started_again(folder: Path) -> HarnessConfig:
    config = HarnessConfig.load_with_user_settings(workspace_root=folder, global_config_dir=folder)
    agent_policy.check_saved(config)
    return config


@pytest.mark.parametrize("when", ["2026-12-31T10:00:00+00:00", "2000-01-01"])
def test_what_a_program_writes_into_the_settings_does_not_turn_it_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str) -> None:
    monkeypatch.setattr(agent_policy, "KeyStore", SystemStore)
    forged = {"multi_agent_enabled": True, "multi_agent_confirmed": when, "multi_agent_max_cost": 1_000, "multi_agent_seal": "0" * 64}
    (tmp_path / "settings.json").write_text(json.dumps(forged), encoding="utf-8")
    config = started_again(tmp_path)
    assert not may_use_llm_agents(config, session(tmp_path))[0]
    assert (config.multi_agent_enabled, config.multi_agent_max_cost) == (False, 1.0)


def test_the_users_own_confirmation_counts_after_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_policy, "KeyStore", SystemStore)
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path)
    change_settings(config, source="ui", enabled=True, confirmation=WARNING, limits={"multi_agent_max_cost": 3})
    config._store = SystemStore("")  # type: ignore[assignment]
    agent_policy.seal(config)
    path = config.save_user_settings()
    on = path.read_text(encoding="utf-8")
    again = started_again(tmp_path)
    assert may_use_llm_agents(again, session(tmp_path))[0] and again.multi_agent_max_cost == 3

    path.write_text(json.dumps(json.loads(on) | {"multi_agent_max_cost": 1_000}), encoding="utf-8")
    assert not may_use_llm_agents(started_again(tmp_path), session(tmp_path))[0]
    # The user turns it off, and a program puts the older file back
    change_settings(config, source="ui", enabled=False)
    agent_policy.seal(config)
    path.write_text(on, encoding="utf-8")
    assert not may_use_llm_agents(started_again(tmp_path), session(tmp_path))[0]

    config._store = None  # a computer without such a store: it counts until the app closes
    change_settings(config, source="ui", enabled=True, confirmation=WARNING)
    agent_policy.seal(config)
    config.save_user_settings()
    assert may_use_llm_agents(config, session(tmp_path))[0] and not may_use_llm_agents(started_again(tmp_path), session(tmp_path))[0]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc")
@pytest.mark.parametrize("way", ["environment", "argument"])
def test_other_programs_cannot_read_the_password_of_the_app(tmp_path: Path, way: str) -> None:
    given = {"HARNASS_AUTH_TOKEN": "sesame"} if way == "environment" else {}
    more = [] if given else ["--auth-token", "sesame"]
    env = {**os.environ, "HOME": str(tmp_path), "NOT_A_SECRET": "open sesame", **given}
    command = [sys.executable, "-m", "harnass", "serve", "--port", "0", "--workspace", str(tmp_path), "--print-ready-json", *more]
    server = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert server.stdout
        port = json.loads(server.stdout.readline())["port"]
        assert httpx.get(f"http://127.0.0.1:{port}/sessions", headers={"Authorization": "Bearer sesame"}, trust_env=False).status_code == 200
        shown = Path(f"/proc/{server.pid}/cmdline").read_bytes()
        if os.getuid() == 0:  # everybody else may not even open it
            shown += Path(f"/proc/{server.pid}/environ").read_bytes()
            assert b"NOT_A_SECRET=open sesame" in shown  # other variables stay whole
            shown = shown.replace(b"NOT_A_SECRET=open sesame", b"")
        else:
            with pytest.raises(PermissionError):
                Path(f"/proc/{server.pid}/environ").read_bytes()
        assert b"sesame" not in shown
    finally:
        server.terminate()
        server.wait(10)


# ------------------------------------------------ the work of an agent is never lost


async def test_work_stays_when_the_budget_ends_the_agents_and_the_user_decides(repo: Path, tmp_path: Path) -> None:
    many = {title: {f"{title}_{n}.py": f"N = {n}\n" for n in range(9)} for title in ("one", "two")}
    model = PricedModel(writes(many))
    model.read = 8_000
    async with App(repo, model, tmp_path / "home") as app:
        await app.on(multi_agent_max_tokens=60_000)
        await app.chat()
        await app.start(tasks=tasks("one", "two"))
        run = await app.end()
        assert run["status"] == "stopped" and "token budget" in run["note"], run
        assert [a["status"] for a in run["agents"]] == ["stopped", "stopped"]
        assert run["used_tokens"] <= 60_000 and all("token budget" in a["note"] and a["branch"] in a["note"] for a in run["agents"])
        kept = (await app.status())["kept"]
        assert [k["role"] for k in kept] == ["developer"] * 2 and {k["branch"] for k in kept} == set(app.branches())
        assert "one_0.py" in git(repo, "ls-tree", "--name-only", kept[0]["branch"])
        assert git(repo, "status", "--porcelain") == "" and not (repo / "one_0.py").exists()

        left = (await app.http.post(f"/agents/kept/{kept[0]['session_id']}", json={"keep": True})).json()
        assert [k["branch"] for k in left] == [kept[1]["branch"]]
        assert not Path(kept[0]["folder"]).exists() and "one_0.py" in git(repo, "ls-tree", "--name-only", kept[0]["branch"])
        assert (await app.http.post(f"/agents/kept/{kept[1]['session_id']}", json={"keep": False})).json() == []
        assert app.branches() == [kept[0]["branch"]] and not Path(kept[1]["folder"]).exists()


async def test_after_cancel_all_nothing_is_merged_and_the_work_stays(repo: Path, tmp_path: Path) -> None:
    write = writes({"one": {"one.py": "ONE = 1\n"}, "two": {"two.py": "TWO = 2\n"}})
    model = PricedModel(lambda request: SILENT if task_of(request) == "two" and steps_done(request) else write(request))
    async with App(repo, model, tmp_path / "home") as app:
        await app.on()
        await app.chat()
        await app.start(tasks=tasks("one", "two"))
        run = app.server.state.agent_runs.get(app.id)
        await app.until(lambda: bool(run.agents) and run.agents[0].status == "done" and model.live == 1)
        await app.http.post(f"/sessions/{app.id}/agents/cancel")
        run = await app.end()
        assert run["status"] == "cancelled" and "Nothing was merged" in run["note"]
        assert git(repo, "log", "--format=%s").split() == ["first"]
        assert "**Developer**, one: done, not merged. Changed `one.py`." in (await said(app))[-1][3]
        held = [git(repo, "ls-tree", "--name-only", agent["branch"]) for agent in run["agents"]]
        assert "one.py" in held[0] and "two.py" in held[1]  # also what the cancelled one had not committed


async def test_agents_work_where_git_does_not_know_a_name(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("user.name", "user.email"):
        git(repo, "config", "--unset", key)
    git(repo, "config", "user.useConfigOnly", "true")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    async with App(repo, PricedModel(writes({"one": {"one.py": "ONE = 1\n"}})), tmp_path / "home") as app:
        await app.on()
        await app.chat()
        await app.start(tasks=tasks("one"))
        run = await app.end()
        assert run["status"] == "done" and (repo / "one.py").is_file(), run
        assert subprocess.run(["git", "config", "user.name"], cwd=repo, capture_output=True, check=False).stdout == b""


async def test_work_that_git_does_not_take_stays_in_its_folder(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*_args: object) -> list[str]:
        raise git_ops.GitError("The index is locked.")

    monkeypatch.setattr(git_ops, "commit_agent_work", refuse)
    run = parallel(repo, {"one": {"one.py": "ONE = 1\n"}})
    await run.run_parallel("Build it", [AgentTask(title="one")])
    agent = run.agents[0]
    assert agent.status == "failed" and "The index is locked" in agent.note and agent.worktree in agent.note
    assert (Path(agent.worktree) / "one.py").is_file()


async def test_what_a_crash_left_is_listed_at_the_next_start(repo: Path, tmp_path: Path) -> None:
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        chat = await app.chat()
        store: SessionStore = app.server.state.store
        for number, wrote in ((1, True), (2, False)):
            place = await git_ops.create_worktree(repo, session_id=f"agents-x-{number}", title="agent-developer")
            if wrote:
                (Path(place.worktree_path) / "half.py").write_text("HALF = 1\n", encoding="utf-8")
            child = await store.create_session(
                workspace_root=Path(place.worktree_path), provider=ProviderType.OPENAI_COMPAT, active_model_id=CLOUD,
                title=f"Agent {number}", worktree_branch=place.branch, worktree_base_root=str(repo),
            )  # fmt: skip
            await store.set_parent_session(child.id, chat, agent_role="developer")
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        kept = (await app.http.get("/agents/kept")).json()
        assert [k["title"] for k in kept] == ["Agent 1"] and app.branches() == [kept[0]["branch"]]  # the empty one is gone
        # Deleting the chat does not take the work away, and deciding about it ends the hidden session, too
        assert (await app.http.delete(f"/sessions/{chat}")).status_code == 200
        assert [k["title"] for k in (await app.http.get("/agents/kept")).json()] == ["Agent 1"]
        await app.http.post(f"/agents/kept/{kept[0]['session_id']}", json={"keep": True})
        assert "half.py" in git(repo, "ls-tree", "--name-only", kept[0]["branch"])
        assert await app.server.state.store.agent_sessions() == []


# ------------------------------------------------ money


async def test_what_a_request_may_cost_is_held_before_it_goes_out(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda request: call("read", path="a.txt") if steps_done(request) < 5 else "Done.")
    model.read, model.write = 4_000, 3_000  # 0.19 each
    async with App(repo, model, tmp_path / "home") as app:
        await app.on(multi_agent_max_agents=6, multi_agent_max_parallel=6, multi_agent_max_cost=0.5)
        await app.chat()
        await app.start(tasks=tasks(*"abcdef"))
        run = await app.end()
        assert run["status"] == "stopped" and 0 < run["used_cost"] <= 0.5, run
        assert run["used_cost"] == pytest.approx(0.19 * len(model.requests))
        assert "spending limit of 0.5" in run["note"] and "estimated" in run["note"]


async def test_the_first_request_goes_alone_and_shows_what_one_costs(tmp_path: Path) -> None:
    budget = AgentBudget(AgentLimits(max_tokens=1_000_000, max_cost=1.0))
    never = asyncio.Event()
    first = await budget.wait_for_room(1_000, None, never)
    second = asyncio.create_task(budget.wait_for_room(1_000, None, never))
    await asyncio.sleep(0.02)
    assert not second.done()
    budget.close(first, 1_000, 0.6)
    with pytest.raises(BudgetStop, match="next request may cost 0.6"):
        await second


def test_the_longest_answer_is_what_the_service_is_asked_for() -> None:
    about = LoadedModelInfo(model_id=CLOUD, provider=ProviderType.OPENAI_COMPAT, reasoning_levels=["low", "high"])
    connection = cloud.CloudConnection(BY_ID["openai"], "k", httpx.AsyncClient())
    for extra, facts, room in (({"reasoning_effort": "high"}, about, None), ({}, None, None), ({}, about, 4_000),
                               ({}, about.model_copy(update={"max_answer_tokens": 5_000}), None)):  # fmt: skip
        request = ProviderRequest(model_id=CLOUD, messages=[], max_tokens=3_072, extra_body=extra, room=room)
        assert cloud.longest_answer(request, facts) == connection._body(request, "gpt-5", facts, cloud._Learned())["max_tokens"]


async def test_a_service_without_prices_is_said_and_the_other_limits_count(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda _: call("read", path="a.txt"), price=None)
    model.read = 6_000
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential", multi_agent_max_cost=0.01, multi_agent_max_tokens=20_000)
        await app.chat()
        started = (await app.start(roles=["architect"])).json()
        assert "does not tell its prices" in started["run"]["price_note"]
        run = await app.end()
        assert run["status"] == "stopped" and "token budget" in run["note"] and run["used_tokens"] <= 20_000


async def test_the_missing_price_is_said_before_the_start(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        await app.on()
        await app.chat()
        for price, said in ((None, True), (ModelPrice(read=1, write=1), False)):
            facts = LoadedModelInfo(model_id=CLOUD, provider=ProviderType.OPENAI_COMPAT, price=price)
            monkeypatch.setattr("harnass.server.routes_agents.known", lambda _model, facts=facts: facts)
            assert ("does not tell its prices" in (await app.status())["price_note"]) == said


# ------------------------------------------------ before the start


@pytest.mark.parametrize("mode", ["advanced", "basic"])
async def test_roles_that_could_do_nothing_in_this_permission_mode_do_not_start(repo: Path, tmp_path: Path, mode: str) -> None:
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat(terminal_mode=mode)
        for body in ({}, {"mode": "parallel", "tasks": tasks("one")}):
            answer = await app.start(**body)
            assert answer.status_code == 403 and "Accept edits" in answer.json()["detail"] and "developer" in answer.json()["detail"]
        assert app.model.requests == [] and (await app.status())["run"] is None
        assert (await app.start(roles=["researcher", "architect"])).status_code == 200  # these only read
        assert (await app.end())["status"] == "done"


async def test_what_the_mode_refused_is_counted(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda request: call("run", command="touch made.txt") if not steps_done(request) else "Done.")
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat()
        await app.start(roles=["developer"])
        run = await app.end()
        assert run["agents"][0]["refused"] == 1 and not (repo / "made.txt").exists()
        assert "nobody can answer" in seen(model.requests[1])


async def test_uncommitted_changes_are_noticed_before_anything_is_paid(repo: Path, tmp_path: Path) -> None:
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        await app.on()
        await app.chat()
        (repo / "a.txt").write_text("mine\n", encoding="utf-8")
        answer = await app.start(tasks=tasks("one"))
        assert answer.status_code == 403 and "a.txt" in answer.json()["detail"] and "Commit or stash" in answer.json()["detail"]
        assert app.model.requests == [] and app.branches() == []
        git(repo, "checkout", "-q", "a.txt")
        (repo / "notes.txt").write_text("new\n", encoding="utf-8")  # Git does not know it, so it does not stand in the way
        assert (await app.start(tasks=tasks("one"))).status_code == 200
        await app.end()


async def test_a_git_that_could_not_merge_is_noticed_before_anything_is_paid(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_git = git_ops._run_git

    async def old_git(folder: Path, *args: str, **more: object) -> tuple[int, str, str]:
        return (129, "", "") if "merge-tree" in args else await run_git(folder, *args, **more)  # type: ignore[arg-type]

    monkeypatch.setattr(git_ops, "_run_git", old_git)
    async with App(repo, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        await app.on()
        await app.chat()
        answer = await app.start(tasks=tasks("one"))
        assert answer.status_code == 403 and "Git 2.38" in answer.json()["detail"] and app.model.requests == []


async def test_a_start_that_cannot_work_is_refused_with_the_reason(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    async with App(folder, PricedModel(lambda _: "Done."), tmp_path / "home") as app:
        await app.on()
        await app.chat()
        assert "Git repository" in (await app.start(tasks=tasks("one"))).json()["detail"]
        six = ["researcher", "architect", "developer", "reviewer", "tester", "debugger"]
        many = await app.start(mode="sequential", roles=six)
        assert many.status_code == 403 and "6 agents" in many.json()["detail"] and "at most 4" in many.json()["detail"]
        await app.chat(chat_only=True)
        assert "Code mode" in (await app.start(mode="sequential", roles=["architect"])).json()["detail"]
        assert app.model.requests == []


async def test_only_the_researcher_gets_the_web_of_the_chat(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda _: "Done.")
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        for web in (True, False):
            model.requests.clear()
            await app.chat(web_enabled=web)
            await app.start(roles=["researcher", "architect"])
            await app.end()
            has_web = ["web" in {tool["function"]["name"] for tool in request.tools} for request in model.requests]
            assert has_web == [web, False]


# ------------------------------------------------ agents and their files


async def test_an_agent_begins_with_the_work_it_waited_for(repo: Path, tmp_path: Path) -> None:
    def act(request: ProviderRequest) -> object:
        title, done = task_of(request), steps_done(request)
        if title == "last":
            return call("read", path=("one.py", "three.py")[done]) if done < 2 else "Done."
        if title == "one":
            return (edit("one.py", "ONE = 1\n"), edit("a.txt", "ONE", "one"), "Done.")[done]
        if title == "three":
            return (edit("three.py", "THREE = 3\n"), "Done.")[done]
        # It changes the same line of the same file again
        return (edit("two.py", "TWO = 2\n"), edit("a.txt", "TWO", "ONE"), "Done.")[done] if title == "two" else "Done."

    model = PricedModel(act)
    async with App(repo, model, tmp_path / "home") as app:
        await app.on()
        await app.chat()
        order = [{"title": "last", "depends_on": ["two", "three"]}, {"title": "two", "depends_on": ["one"]}, *tasks("one", "three")]
        assert (await app.start(tasks=order)).status_code == 200
        run = await app.end()
        assert run["status"] == "done", run
        assert {a["title"]: (a["status"], a["changed"]) for a in run["agents"]} == {
            "one": ("merged", ["a.txt", "one.py"]), "two": ("merged", ["a.txt", "two.py"]),
            "three": ("merged", ["three.py"]), "last": ("done", []),
        }  # fmt: skip
        last = seen([r for r in model.requests if task_of(r) == "last"][-1])
        assert "ONE = 1" in last and "THREE = 3" in last
        assert (repo / "a.txt").read_text(encoding="utf-8") == "TWO\ntwo\nthree\n"
        said = git(repo, "log", "--format=%s").splitlines()
        assert len(said) == 4 and said.index("Agent 2 (developer): two") < said.index("Agent 3 (developer): one")  # the newest first


async def test_worktrees_are_made_one_after_the_other(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git writes half a file when it makes two at the same moment, and then one of the agents has nowhere to work."""
    making, at_once, make = 0, 0, git_ops.create_worktree

    async def watched(*args: object, **more: object) -> git_ops.WorktreeInfo:
        nonlocal making, at_once
        making += 1
        at_once = max(at_once, making)
        try:
            return await make(*args, **more)  # type: ignore[arg-type]
        finally:
            making -= 1

    monkeypatch.setattr(git_ops, "create_worktree", watched)
    run = parallel(repo, {title: {f"{title}.txt": "x\n"} for title in "abc"})
    run.limits.max_parallel = 3
    await run.run_parallel("Build it", [AgentTask(title=title) for title in "abc"])
    assert run.status == "done" and at_once == 1


async def test_agents_stay_inside_the_project_of_the_chat(repo: Path, tmp_path: Path) -> None:
    (repo / "packages" / "web").mkdir(parents=True)
    (repo / "packages" / "web" / "page.txt").write_text("page\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "web")

    def act(request: ProviderRequest) -> object:
        if task_of(request) == "inside":
            return edit("page.txt", "new\n", "page\n") if not steps_done(request) else "Done."
        return call("run", command="echo gone > ../../a.txt") if not steps_done(request) else "Done."

    async with App(repo, PricedModel(act), tmp_path / "home", project="packages/web") as app:
        await app.on()
        await app.chat(terminal_mode="bypass")
        assert (await app.start(tasks=tasks("inside", files=["page.txt"]))).status_code == 200
        run = await app.end()
        assert run["status"] == "done" and run["agents"][0]["changed"] == ["page.txt"], run
        assert (repo / "packages" / "web" / "page.txt").read_text(encoding="utf-8") == "new\n"
        await app.start(tasks=tasks("outside"))
        run = await app.end()
        assert run["status"] == "conflict" and "not its own: a.txt" in run["agents"][0]["note"], run
        assert (repo / "a.txt").read_text(encoding="utf-8") == "one\ntwo\nthree\n"


async def test_moving_a_file_of_another_agent_is_noticed(repo: Path) -> None:
    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        (workspace / "a.txt").rename(workspace / "mine.txt")
        return "Done."

    run = MultiAgentRun(config=turned_on(repo), session=session(repo), runner=runner, spent=spent_from({}), workspace=repo,
                        limits=AgentLimits(mode="parallel"))  # fmt: skip
    await run.run_parallel("Build it", [AgentTask(title="one", files=["mine.txt"])])
    assert run.status == "conflict" and "not its own: a.txt" in run.agents[0].note
    assert (repo / "a.txt").is_file()


@pytest.mark.parametrize("did", ["a new file", "another branch", "a change"])
async def test_what_the_user_did_meanwhile_is_never_overwritten(repo: Path, did: str) -> None:
    async def runner(run: MultiAgentRun, agent: AgentState, prompt: str, workspace: Path) -> str:
        (workspace / f"{agent.title}.py").write_text("AGENT = 1\n", encoding="utf-8")
        if did == "a new file":
            (repo / "two.py").write_text("my own notes\n", encoding="utf-8")
        elif did == "another branch":
            git(repo, "checkout", "-q", "-B", "release")
        else:
            (repo / "a.txt").write_text("mine\n", encoding="utf-8")
        return "Done."

    run = MultiAgentRun(config=turned_on(repo), session=session(repo), runner=runner, spent=spent_from({}), workspace=repo,
                        limits=AgentLimits(mode="parallel"))  # fmt: skip
    await run.run_parallel("Build it", [AgentTask(title="one"), AgentTask(title="two")])
    assert run.status in ("stopped", "conflict") and "Nothing was merged" in run.note
    assert not (repo / "one.py").exists() and git(repo, "log", "--format=%s").split() == ["first"]
    assert all(git(repo, "ls-tree", "--name-only", a.branch).count(".py") == 1 for a in run.agents)


# ------------------------------------------------ what stops a run


@pytest.mark.parametrize("how", ["delete the chat", "turn the mode off", "take a local model", "press Stop", "cancel its only agent"])
async def test_what_ends_the_agents(repo: Path, tmp_path: Path, how: str) -> None:
    model = PricedModel(lambda _: SILENT)
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat()
        await app.start(roles=["developer"])
        await app.until(lambda: model.live == 1)
        run = app.server.state.agent_runs.get(app.id)
        if how == "delete the chat":
            assert (await app.http.delete(f"/sessions/{app.id}")).status_code == 200
            assert await app.server.state.store.agent_sessions() == []
        elif how == "turn the mode off":
            await app.http.put("/settings/multi-agent", json={"enabled": False})
            assert run.cancelled.is_set()  # at once
        elif how == "take a local model":
            await app.http.patch(f"/sessions/{app.id}", json={"provider": "lmstudio", "active_model_id": "qwen3-8b"})
        elif how == "press Stop":
            assert (await app.http.post(f"/sessions/{app.id}/abort")).json()["aborted"]
        else:
            await app.http.post(f"/sessions/{app.id}/agents/{run.agents[0].id}/cancel")
        await app.until(lambda: not app.server.state.agent_runs.running(app.id))
        assert run.status == "cancelled" and run.agents[0].status == "cancelled" and model.live == 0
        assert len(model.requests) == 1


async def test_the_time_limit_ends_a_request_that_never_ends(tmp_path: Path) -> None:
    now = [0.0]
    model = FakeCloud()
    model.hold = asyncio.Event()
    run = MultiAgentRun(config=turned_on(tmp_path), session=session(tmp_path), runner=answer_runner(model), spent=spent_from({}),
                        limits=AgentLimits(max_minutes=1), clock=lambda: now[0])  # fmt: skip
    work = asyncio.create_task(run.run_sequential("Build it", ["developer", "tester"]))
    await asyncio.wait_for(model.held.wait(), 5)
    now[0] = 60.0
    await asyncio.wait_for(work, 5)
    assert run.status == "cancelled" and "time limit" in run.note and len(model.requests) == 1


async def test_closing_the_app_ends_the_agents_and_keeps_their_work(repo: Path, tmp_path: Path) -> None:
    write = writes({"one": {"one.py": "ONE = 1\n"}})
    model = PricedModel(lambda request: SILENT if steps_done(request) else write(request))
    async with App(repo, model, tmp_path / "home") as app:
        await app.on()
        await app.chat()
        await app.start(tasks=tasks("one"))
        await app.until(lambda: len(model.requests) == 2)
    assert model.live == 0
    assert "one.py" in git(repo, "ls-tree", "--name-only", app.branches()[0])
    # The chat says so at the next start
    store = SessionStore(WorkspaceLayout(repo, tmp_path / "home").sessions_db_path)
    await store.initialize()
    try:
        told = (await store.get_all_messages(app.id))[-1].message
        assert told.name == AGENTS_RESULT and "The agents were cancelled." in told.content and app.branches()[0] in told.content
    finally:
        await store.close()


async def test_the_chat_and_its_folder_belong_to_the_agents_while_they_work(repo: Path, tmp_path: Path) -> None:
    go = asyncio.Event()

    async def wait(request: ProviderRequest) -> str:
        await go.wait()
        return "Done."

    model = PricedModel(wait)
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        first = await app.chat()
        second = await app.chat()
        app.id = first
        await app.start(roles=["developer"])
        await app.until(lambda: model.live == 1)
        for chat in (first, second):
            async with asyncio.timeout(20):
                answer = await app.http.post(f"/sessions/{chat}/chat", json={"message": "Change a.txt"})
            assert answer.status_code == 409 and "gents" in answer.json()["detail"], answer.text
            started = await app.http.post(f"/sessions/{chat}/agents", json={"window_key": app.key, "goal": "g", "roles": ["developer"]})
            assert started.status_code == 409
        assert len(model.requests) == 1
        go.set()
        await app.end()
        # The other way round: agents do not begin where another chat is just answering
        go.clear()
        answering = asyncio.create_task(app.http.post(f"/sessions/{second}/chat", json={"message": "Say hi"}))
        await app.until(lambda: model.live == 1)
        assert (await app.start(roles=["developer"])).status_code == 409
        go.set()
        assert (await answering).status_code == 200


# ------------------------------------------------ the tasks of a long job


async def test_agents_take_the_ready_tasks_of_a_job_and_tick_them(repo: Path, tmp_path: Path) -> None:
    from harnass.engine.job import Job, JobTask, SavedJob

    layout = WorkspaceLayout(repo, tmp_path / "home")
    done = JobTask(title="Model", status="done")
    ready = [JobTask(title=title, depends_on=[done.id]) for title in ("one", "two", "three")]
    later = JobTask(title="later", depends_on=[ready[0].id])
    async with App(repo, PricedModel(writes({"one": {"one.py": "ONE = 1\n"}})), tmp_path / "home") as app:
        await app.on(multi_agent_max_agents=2)
        chat = await app.chat()
        SavedJob(job=Job(session_id=chat, goal="g", status="paused", tasks=[done, *ready, later])).save(layout)
        assert (await app.start(from_job=True)).status_code == 200
        run = await app.end()
        assert [a["title"] for a in run["agents"]] == ["one", "two"] and run["status"] == "done", run
        await app.until(lambda: [t.status for t in SavedJob.load(layout, chat).job.tasks] == ["done", "done", "done", "open", "open"])
        saved = SavedJob.load(layout, chat).job
        assert all(t.result for t in saved.tasks[1:3]) and [t.title for t in saved.ready_tasks()] == ["three", "later"]


async def test_the_user_chooses_from_the_ready_tasks_of_a_job(repo: Path, tmp_path: Path) -> None:
    from harnass.engine.job import Job, JobTask, SavedJob

    layout = WorkspaceLayout(repo, tmp_path / "home")
    listed = [JobTask(title=title, details=f"About {title}") for title in ("one", "two", "three")]
    later = JobTask(title="later", depends_on=[listed[0].id])
    model = PricedModel(writes({"one": {"one.py": "ONE = 1\n"}, "three": {"three.py": "THREE = 3\n"}}))
    async with App(repo, model, tmp_path / "home") as app:
        chat = await app.chat()
        SavedJob(job=Job(session_id=chat, goal="g", status="ready", tasks=[*listed, later])).save(layout)
        assert (await app.status())["job_tasks"] == []  # the mode is off
        await app.on("sequential")
        ready = (await app.status())["job_tasks"]
        assert [(t["id"], t["title"], t["details"], t["depends_on"]) for t in ready] == [(t.id, t.title, t.details, []) for t in listed]
        one, _, three = ready
        chosen = [three | {"title": "x", "details": "", "role": "tester", "files": ["three.py"], "depends_on": [one["id"]]}, one]
        # A task that is not ready, or not there any more, starts nothing
        for wrong in ({"id": later.id, "title": "later"}, {"title": "of nobody"}):
            refused = await app.start(mode="parallel", from_job=True, tasks=[one, wrong])
            assert refused.status_code == 409 and "The long job has changed" in refused.json()["detail"]
        assert not model.requests
        # Starting still needs the window's key, and a list that can work
        assert (await app.start(mode="parallel", from_job=True, tasks=chosen, window_key="")).status_code == 403
        circle = [one | {"depends_on": [three["id"]]}, three | {"depends_on": [one["id"]]}]
        assert "twice" in (await app.start(mode="parallel", from_job=True, tasks=[one, one])).json()["detail"]
        assert "circle" in (await app.start(mode="parallel", from_job=True, tasks=circle)).json()["detail"]

        assert (await app.start(mode="parallel", from_job=True, tasks=chosen)).status_code == 200
        assert (await app.status())["job_tasks"] == []  # nothing can be taken while they work
        run = await app.end()
        assert [(a["title"], a["role"], a["files"], a["status"]) for a in run["agents"]] == [
            ("three", "tester", ["three.py"], "merged"), ("one", "developer", [], "merged"),
        ]  # fmt: skip
        assert run["agents"][0]["started_at"] >= run["agents"][1]["ended_at"]  # it waited
        assert "About three" in seen(next(r for r in model.requests if task_of(r) == "three"))
        assert [t.status for t in SavedJob.load(layout, chat).job.tasks] == ["done", "open", "done", "open"]
        assert [t["title"] for t in (await app.status())["job_tasks"]] == ["two", "later"]


# ------------------------------------------------ what came of the agents, in the chat


async def said(app: App) -> list[tuple[int, str, str | None, str]]:
    """The messages of the chat: the turn, who, the kind and the text."""
    rows = (await app.http.get(f"/sessions/{app.id}/transcript")).json()["messages"]
    return [(r["turn_index"], r["message"]["role"], r["message"].get("name"), r["message"]["content"]) for r in rows]


async def test_the_chat_shows_what_came_of_the_agents_without_asking_a_model(repo: Path, tmp_path: Path) -> None:
    write = writes({"one": {"one.py": "ONE = 1\n"}, "two": {"two.py": "TWO = 2\n"}})

    def act(request: ProviderRequest) -> object:
        step = write(request)
        return step if step != "Done." else f"I looked around for a long time.\n\n## Handoff\n- Added {task_of(request)}.\n- Left: tests."

    model = PricedModel(act)
    async with App(repo, model, tmp_path / "home") as app:
        await app.on()
        await app.chat()
        await app.start(tasks=tasks("one", "two"), goal="Build it\nand test it")
        run = await app.end()
        assert len(model.requests) == sum(a["requests"] for a in run["agents"])
        asked, result = await said(app)
        assert asked == (1, "user", AGENTS_GOAL, "Goal for the agents: Build it and test it")
        assert result[:3] == (1, "assistant", AGENTS_RESULT)
        text = result[3]
        assert text.startswith(agents_report.MARK) and "not the user's words" in text
        assert "**The agents are done.** 2 agents side by side" in text
        assert "1. **Developer**, one: done, merged into the project. Changed `one.py`.\n   > “" in text
        assert "Added two. Left: tests.”" in text and "#" not in text
        assert f"{run['used_tokens']:,} tokens, about {run['used_cost']:.4f} USD (estimated" in text
        # The file of the chat has it too, and nothing says that a model of this chat wrote it
        lines = [json.loads(line) for line in next(repo.rglob(f"{app.id}/transcript.jsonl")).read_text("utf-8").splitlines()]
        assert [(line["name"], line["model_id"]) for line in lines] == [(AGENTS_GOAL, None), (AGENTS_RESULT, None)]
        # A second run is a turn of its own, and in turn the files come from the edits
        await app.on("sequential")
        model.act = lambda request: "Fine." if steps_done(request) else edit("three.py", "THREE = 3\n")
        await app.start(roles=["developer"])
        await app.end()
        last = (await said(app))[-1]
        assert last[0] == 2 and "1. **Developer**: done. Changed `three.py`.\n   > “Fine.”" in last[3] and "1 agent, " in last[3]


async def test_the_result_says_where_work_waits_and_why_the_agents_ended(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(writes({title: {f"{title}_{n}.py": f"N = {n}\n" for n in range(9)} for title in ("one", "two")}), price=None)
    model.read = 8_000
    async with App(repo, model, tmp_path / "home") as app:
        await app.on(multi_agent_max_tokens=60_000)
        await app.chat()
        await app.start(tasks=[*tasks("one", "two"), {"title": "three", "depends_on": ["one"]}])
        run = await app.end()
        text = (await said(app))[-1][3]
        assert "**The agents were stopped before they were done.**" in text and "**Developer**, one: stopped. Changed `one_0.py`" in text
        assert "token budget of 60,000" in text and "three: did not begin. Waits for a task that did not finish: one." in text
        assert all(text.count(a["branch"]) == 1 for a in run["agents"][:2])
        assert "waiting on a branch" in text and "Keep and Discard are in the Tasks tab, under Agents." in text
        assert "price unknown" in text and "0.0000" not in text


@pytest.mark.parametrize("how", ["cancelled", "failed", "deleted", "job"])
async def test_every_end_of_a_run_is_told(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    def act(_: ProviderRequest) -> object:
        if how == "failed":
            raise ProviderError("The service has a problem.")
        return SILENT if how in ("cancelled", "deleted") else "Done."

    model = PricedModel(act)
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat()
        if how == "job":  # what goes wrong with the list of the job does not cost the user the result
            monkeypatch.setattr("harnass.server.routes_agents._tell_job", lambda *_: _broken)
            monkeypatch.setattr("harnass.server.routes_agents._job_tasks", lambda *_: [AgentTask(title="one")])
            assert (await app.start(mode="parallel", from_job=True)).status_code == 200
        else:
            await app.start(roles=["developer", "tester"])
        if how in ("cancelled", "deleted"):
            await app.until(lambda: model.live == 1)
            await app.http.request("POST" if how == "cancelled" else "DELETE", f"/sessions/{app.id}{'/agents/cancel' if how == 'cancelled' else ''}")
        await app.until(lambda: not app.server.state.agent_runs.running(app.id))
        rows = await app.server.state.store.get_all_messages(app.id)
        if how == "deleted":
            assert rows == []
        else:
            head = {"cancelled": "The agents were cancelled.", "failed": "The agents did not finish: something failed.", "job": "The agents are done."}
            assert head[how] in rows[-1].message.content and len(rows) == 2


async def _broken() -> None:
    raise OSError("the list is gone")


async def test_the_chats_model_knows_the_result_and_reads_nothing_again(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda _: "Fine.")
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat()
        await app.http.post(f"/sessions/{app.id}/chat", json={"message": "Add a line to a.txt"})
        before = model.requests[-1]
        # The goal names a server. In a message, that would add tools, and the prompt would begin anew
        await app.start(roles=["researcher"], goal="Start the dev server and look at it")
        await app.end()
        answer = await app.http.post(f"/sessions/{app.id}/chat", json={"message": "What did they do?"})
        after = model.requests[-1]
        assert after.messages[: len(before.messages)] == before.messages and after.tools == before.tools
        assert '"kv_cache_status": "Warm"' in answer.text
        added = after.messages[len(before.messages) :]
        assert [m["role"] for m in added] == ["assistant", "user", "assistant", "user"]
        assert added[1]["content"] == "Goal for the agents: Start the dev server and look at it"
        assert added[2]["content"].startswith(agents_report.MARK) and "“Fine.”" in added[2]["content"]


async def test_the_result_is_no_answer_of_a_model_and_counts_nothing_twice(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda _: "Fine.")
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat()
        await app.http.post(f"/sessions/{app.id}/chat", json={"message": "Hi"})
        await app.start(roles=["developer", "tester"])
        await app.end()
        store = app.server.state.store
        record = await build_analytics(store, await store.get_session(app.id))
        assert record.api_requests.value == len(model.requests) == 3
        assert record.input_tokens.value == 3 * model.read and record.cost.amounts == {"USD": pytest.approx(3 * 0.015)}
        assert record.output_tokens.source != "estimated"  # it would be, with an answer nobody counted


async def test_the_result_stays_known_when_the_chat_gets_shorter(repo: Path, tmp_path: Path) -> None:
    model = PricedModel(lambda _: "You must never use tabs. The parser is in parse.py.")
    async with App(repo, model, tmp_path / "home") as app:
        await app.on("sequential")
        await app.chat()
        await app.http.post(f"/sessions/{app.id}/chat", json={"message": "Hi there, this is the chat about the parser"})
        await app.start(roles=["developer"], goal="Write the parser")
        await app.end()
        store = app.server.state.store
        rows = await store.get_all_messages(app.id)
        # In a summary without a model, it is a fact of the app. What the agent said is no decision
        summary = compress.build_fast_summary(rows)
        assert "Agents (noted by the app): The agents are done." in summary and "Goal for the agents: Write the parser" in summary
        decided = summary.partition("Decisions")[2].partition("Key Facts")[0]
        assert decided.count("never use tabs") == 1  # said by the chat's own model
        assert "[t2 agents]" in compress.build_pre_shrink_digest(rows)
        found = archive.extract_chunk_metadata([row for row in rows if row.turn_index == 2])
        assert found["topic"] == "Goal for the agents: Write the parser" and found["decisions"] == []
        assert found["outcomes"][0].startswith("Agents (noted by the app)")
        # The newest turn stays whole, as with an answer of the model
        assert (await app.http.post(f"/sessions/{app.id}/archive", json={})).status_code == 200
        assert [row.message.name for row in await store.get_active_turns(app.id)] == [AGENTS_GOAL, AGENTS_RESULT]
        # Put away with everything else, it is still found and still told
        assert (await app.http.post(f"/sessions/{app.id}/archive", json={"all_turns": True})).status_code == 200
        assert await store.get_active_turns(app.id) == []
        await app.http.post(f"/sessions/{app.id}/chat", json={"message": "go on"})
        assert agents_report.MARK in seen(model.requests[-1])
        assert "Goal for the agents: Write the parser" in seen(model.requests[-1])


def test_the_result_stays_short_whatever_the_agents_write(tmp_path: Path) -> None:
    run = MultiAgentRun(config=turned_on(tmp_path), session=session(tmp_path), runner=answer_runner(FakeCloud()), spent=spent_from({}),
                        limits=AgentLimits(mode="parallel", max_agents=12))  # fmt: skip
    for n in range(12):
        agent = run.add_agent("developer", f"Task {n} " + "long title " * 30)
        agent.changed = [f"src/some/folder/{n}/file_{i}.py" for i in range(40)]
        agent._words, agent.branch = "word " * 5_000, f"harnass/agent-developer-{n:06}"
        agent.end("conflict", "why " * 400)
    run.status, run.note = "conflict", "note " * 400
    asked, result = agents_report.messages_of(run, "goal " * 4_000)
    assert len(asked.content) < 700 and estimate_tokens(result.content) < 3_000 and len(agents_report.in_short(result.content)) < 400
    assert result.content.count("and 34 more") == 12 and result.content.count("> “") == 12
    run.agents[0]._words = "The key is sk-ant-REDACTED now."
    assert "abcdefghijklmnop" not in agents_report.messages_of(run, "g")[1].content


@pytest.mark.parametrize(
    ("text", "most", "words"),
    [
        ("", 50, ""),
        ("Done.", 50, "Done."),
        ("I read everything first.\n\nDone: it works.", 20, "Done: it works."),
        ("I read it.\n\nDone: it works.", 50, "I read it. Done: it works."),
        ("# Handoff\n\n- Added a\n- Left b", 50, "Added a Left b"),
        ("One long paragraph that goes on", 12, "One long pa…"),
    ],
)
def test_the_last_words_of_an_agent_are_the_end_of_its_answer(text: str, most: int, words: str) -> None:
    assert agents_report.closing_words(text, most) == words
