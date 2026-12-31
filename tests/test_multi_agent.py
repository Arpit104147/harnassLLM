"""Multi-Agent Mode (0.9.4 phase 11): only for cloud models, only after the user's confirmation, within its budget."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.agent_policy import (
    WARNING_TEXT,
    WARNING_TITLE,
    MultiAgentRefused,
    change_settings,
    may_use_llm_agents,
)
from harnass.engine.agents import AgentBudget, AgentLimits, AgentState, AgentTask, BudgetStop, MultiAgentRun
from harnass.engine.explore import ExploreResult
from harnass.engine.loop import AgentLoop
from harnass.engine.tool_schemas import build_tool_schemas
from harnass.models import LoadedModelInfo, SessionInfo, ToolCall
from harnass.permissions.protected import is_sensitive_path
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import registry
from harnass.tools.registry import attach_phase2_tools, build_phase2_bundle
from tests.fakes.jobs import ScriptedModel

CLOUD = "cloud/openai/gpt-5"
WARNING = f"{WARNING_TITLE} {WARNING_TEXT}"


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
    server = create_app(config, adapter_overrides={ProviderType.OPENAI_COMPAT: model, ProviderType.LM_STUDIO: model})
    async with server.router.lifespan_context(server):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server), base_url="http://test", timeout=60) as http:
            yield http, config, model


async def test_only_the_settings_route_with_the_exact_warning_turns_it_on(app) -> None:
    http, config, _ = app
    # The general settings route refuses it, as a command of a model would use it
    refused = await http.patch("/settings", json={"multi_agent_enabled": True, "multi_agent_confirmed": "2026-12-31T10:00:00"})
    assert refused.status_code == 403 and not config.multi_agent_enabled
    for body in ({"enabled": True}, {"enabled": True, "confirmation": WARNING_TITLE}, {"enabled": True, "confirmation": "I accept"}):
        answer = await http.put("/settings/multi-agent", json=body)
        assert answer.status_code == 403, body
    assert not config.multi_agent_enabled and not config.multi_agent_confirmed

    shown = (await http.get("/settings/multi-agent")).json()
    assert (shown["warning_title"], shown["warning_text"]) == (WARNING_TITLE, WARNING_TEXT)
    turned = (await http.put("/settings/multi-agent", json={"enabled": True, "confirmation": WARNING, "multi_agent_max_agents": 3})).json()
    assert turned["multi_agent_enabled"] and turned["multi_agent_confirmed"] and turned["multi_agent_max_agents"] == 3
    saved = json.loads(config.settings_json_path.read_text(encoding="utf-8"))
    assert saved["multi_agent_enabled"] is True and saved["multi_agent_confirmed"] == turned["multi_agent_confirmed"]

    off = (await http.put("/settings/multi-agent", json={"enabled": False})).json()
    assert (off["multi_agent_enabled"], off["multi_agent_confirmed"]) == (False, "")


async def test_a_local_chat_cannot_start_agents_and_a_cloud_chat_runs_them_in_turn(app) -> None:
    http, config, model = app
    await http.put("/settings/multi-agent", json={"enabled": True, "confirmation": WARNING})
    base = {"workspace_root": str(config.workspace_root), "terminal_mode": "accept_edits"}
    local = (await http.post("/sessions", json={**base, "provider": "lmstudio", "active_model_id": "qwen3-8b"})).json()["id"]
    refused = await http.post(f"/sessions/{local}/agents", json={"goal": "Build it"})
    assert refused.status_code == 403 and "cloud" in refused.json()["detail"]
    assert (await http.get(f"/sessions/{local}/agents")).json()["allowed"] is False

    cloud = (await http.post("/sessions", json={**base, "provider": "openai_compat", "active_model_id": CLOUD})).json()["id"]
    model.script += ["The plan: one file.", "Made the file."]
    started = await http.post(f"/sessions/{cloud}/agents", json={"goal": "Build it", "roles": ["architect", "developer"]})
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
    # Each agent is a session of its own, tied to the chat, so its usage is never hidden
    agents = {a["session_id"] for a in run["agents"]}
    listed = {s["id"]: s for s in (await http.get("/sessions")).json()}
    assert agents <= listed.keys() and {listed[a]["parent_session_id"] for a in agents} == {cloud}
    assert {listed[a]["active_model_id"] for a in agents} == {CLOUD}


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


async def test_a_request_is_refused_while_another_one_holds_the_rest_of_the_budget(tmp_path: Path) -> None:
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
    with pytest.raises(BudgetStop, match="still running"):
        await ask(run.adapter_for(two, model), two)
    model.hold.set()
    assert await first == "ok"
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

    class Ordered(Job):
        def ready_tasks(self) -> list[JobTask]:
            return self.tasks[1:]

    ordered = Ordered(session_id="s", goal="g", tasks=job.tasks)
    assert [t.title for t in tasks_of_job(ordered)] == ["next", "later"]
