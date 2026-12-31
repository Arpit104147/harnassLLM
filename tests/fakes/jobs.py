"""A running server with a scripted model, to work through long jobs without a real one."""

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app

PYTEST = f"{sys.executable} -m pytest -q -p no:cacheprovider -p no:asyncio -p no:anyio"
QUICK = f"{sys.executable} -S {Path(__file__).with_name('quick_tests.py')}"
SILENT = object()  # the engine sends nothing for a long time

Step = str | Exception | ProviderStreamChunk | object | Callable[[ProviderRequest], Any]


def call(tool: str, **arguments: str) -> ProviderStreamChunk:
    """Let the model use a tool."""
    function = {"name": tool, "arguments": json.dumps(arguments)}
    return ProviderStreamChunk(tool_call_deltas=[{"index": 0, "id": "c", "function": function}])


def edit(path: str, new: str, old: str = "") -> ProviderStreamChunk:
    """Let the model write a whole file, or replace the text `old` in it."""
    return call("edit", path=path, old=old, new=new)


def task_list(*tasks: tuple[str, str]) -> str:
    """The list of tasks as a model writes it."""
    return json.dumps({"tasks": [{"title": title, "details": details} for title, details in tasks]})


class ScriptedModel(BaseProviderAdapter):
    """Answers every request with the next step of its script, and keeps what it was asked."""

    def __init__(self) -> None:
        self.script: list[Step] = []
        self.requests: list[ProviderRequest] = []
        self.waiting = asyncio.Event()  # set when it got to a `SILENT` step

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        assert self.script, f"Nobody told the model what to answer to {request.messages[-1]}"
        step = self.script.pop(0)
        if callable(step):
            step = step(request)
        if isinstance(step, Exception):
            raise step
        if step is SILENT:
            self.waiting.set()
            await asyncio.sleep(3600)
        yield step if isinstance(step, ProviderStreamChunk) else ProviderStreamChunk(content_delta=step)

    def read(self, number: int = -1) -> str:
        """Return the last thing the model read in one of its requests."""
        return self.requests[number].messages[-1]["content"]


class JobServer:
    """The app with one Code session in an empty project."""

    def __init__(self, folder: Path, model: ScriptedModel | None = None, **settings: Any) -> None:
        self.root = folder / "repo"
        self.root.mkdir(exist_ok=True)
        self.model = model or ScriptedModel()
        settings.setdefault("second_look", False)  # it would need one more step in every script
        self.config = HarnessConfig(
            workspace_root=self.root, global_config_dir=folder / ".global", auto_index_graph=False, **settings
        )
        self.app = create_app(self.config, adapter_overrides={ProviderType.LM_STUDIO: self.model})
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test", timeout=60
        )
        self.id = ""

    async def __aenter__(self) -> "JobServer":
        self._lifespan = self.app.router.lifespan_context(self.app)
        await self._lifespan.__aenter__()
        sessions = (await self.http.get("/sessions")).json()
        self.id = sessions[0]["id"] if sessions else await self.new_session()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.http.aclose()
        await self._lifespan.__aexit__(*exc)

    async def new_session(self, **more: Any) -> str:
        body = {
            "workspace_root": str(self.root), "active_model_id": "smolswarm-9b",
            "terminal_mode": "accept_edits", **more,
        }  # fmt: skip
        return (await self.http.post("/sessions", json=body)).json()["id"]

    # ------------------------------------------------------------------ files

    def write(self, name: str, text: str) -> None:
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def files(self) -> dict[str, str]:
        """Return what the project holds, without what belongs to the app."""
        inside = (p.relative_to(self.root) for p in sorted(self.root.rglob("*")) if p.is_file())
        return {
            p.as_posix(): (self.root / p).read_text()
            for p in inside
            if not {".harness", "__pycache__", ".venv"} & set(p.parts)
        }

    @property
    def job_file(self) -> Path:
        return self.root / ".harness" / "sessions" / self.id / "job.json"

    # ------------------------------------------------------------------ routes

    async def job(self) -> dict[str, Any]:
        return (await self.http.get(f"/sessions/{self.id}/job")).json()

    async def post(self, path: str = "", **body: Any) -> httpx.Response:
        return await self.http.post(f"/sessions/{self.id}/job{path}", json=body)

    async def put(self, tasks: list[dict[str, Any]], check_command: str = "") -> httpx.Response:
        body = {"tasks": tasks, "check_command": check_command}
        return await self.http.put(f"/sessions/{self.id}/job", json=body)

    async def plan(self, goal: str, *tasks: tuple[str, str], check: str = "") -> dict[str, Any]:
        """Make a job with these tasks, and set the command that checks them."""
        # A model has to read a file before it may write over it
        looks = [call("read", path=name) for name in self.files()]
        self.model.script += [*looks, "1. Do it.", task_list(*tasks)]
        assert (await self.post(goal=goal)).status_code == 200
        return (await self.put((await self.job())["tasks"], check)).json()

    async def run(self, *script: Step) -> list[tuple[str, dict[str, Any]]]:
        """Start the job or go on with it, and return all events."""
        self.model.script += script
        return events(await self.post("/run"))

    async def run_until_silent(self, *script: Step) -> asyncio.Task[httpx.Response]:
        """Start the job, and return as soon as the model is silent."""
        self.model.script += script
        running = asyncio.create_task(self.post("/run"))
        await asyncio.wait_for(self.model.waiting.wait(), timeout=20)
        self.model.waiting.clear()
        return running

    async def pause(self) -> None:
        assert (await self.http.post(f"/sessions/{self.id}/abort")).json()["aborted"]

    async def messages(self) -> list[dict[str, Any]]:
        transcript = (await self.http.get(f"/sessions/{self.id}/transcript")).json()
        return [row["message"] for row in transcript["messages"]]


def events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    """Read an event stream."""
    assert response.status_code == 200, response.text
    found = []
    for block in response.text.split("\n\n"):
        if block.startswith("event: "):
            kind, data = block.split("\n", 1)
            found.append((kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return found


def only(kind: str, stream: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Return the data of all events of one kind."""
    return [data for name, data in stream if name == kind]
