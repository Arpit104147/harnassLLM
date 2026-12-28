"""A scripted model and a stand-in for the web, to work through a research without either."""

import json
import re
from pathlib import Path
from typing import Any

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.providers.base import ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from tests.fakes.jobs import SILENT, JobServer, ScriptedModel

TOWER = """# Eiffel Tower

## Height

The Eiffel Tower is a wrought-iron lattice tower on the Champ de Mars in Paris, France. It is 330 metres
tall, about the same height as an 81-storey building, and was the tallest man-made structure in the world
for forty years until the Chrysler Building in New York City was finished in 1930.

## Building

Construction of the tower began in January 1887 and it was completed in March 1889. About 300 workers
joined together more than 18,000 pieces of wrought iron with two and a half million rivets. The company
of the engineer Gustave Eiffel designed and built it for the World's Fair of 1889 in Paris.
"""


def kind_of(request: ProviderRequest) -> str:
    """Say which small job a request asks for."""
    text = request.messages[-1]["content"]
    for start, kind in (
        ("Split a question", "split"),
        ("Write each question so", "alone"),
        ("Answer in at most 12 words", "answer"),
        ("Compare an answer", "compare"),
        ("Write search words", "queries"),
        ("Read the passages", "facts"),
        ("Answer a question in 2 to 5", "write"),
        ("Answer in 2 to 5 short", "knows"),
        ("Write the short answer", "summary"),
        ("Read this problem", "problem"),
        ("Give two different ways", "ways"),
        ("Give one more way", "ways"),
        ("Give 3 ideas", "ideas"),
        ("Give 5 ideas", "ideas"),
        ("Work out this problem", "work"),
        ("Name what is still missing", "gaps"),
        ("Compare an idea", "closest"),
        ("Judge an idea", "judge"),
    ):
        if text.startswith(start):
            return kind
    return "chat"


class ResearchModel(ScriptedModel):
    """Answers each kind of request with what was set for it, again and again.

    A value may be a text, a JSON object, a list of those (one after the other, the last one stays),
    a function of the request, an exception, or `SILENT`.
    """

    def __init__(self, **answers: Any) -> None:
        super().__init__()
        self.answers: dict[str, Any] = answers
        self.without_shapes = False  # a server that does not know `response_format`

    def asked(self, kind: str) -> list[str]:
        return [r.messages[-1]["content"] for r in self.requests if kind_of(r) == kind]

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        if self.without_shapes and "response_format" in request.extra_body:
            raise ProviderError("Unknown field response_format")
        step = self.answers[kind_of(request)]
        if isinstance(step, list):
            step = step.pop(0) if len(step) > 1 else step[0]
        if callable(step):
            step = step(request)
        if step is SILENT:
            self.script = [SILENT]
            async for chunk in super().stream_chat(request, cancel_event):
                yield chunk
            return
        self.requests.append(request)
        if isinstance(step, Exception):
            raise step
        yield ProviderStreamChunk(content_delta=step if isinstance(step, str) else json.dumps(step))


class FakeWeb:
    """Pages by their address. Every search finds all of them, unless `results` says otherwise."""

    def __init__(self, pages: dict[str, tuple[str, str]] | None = None) -> None:
        self.pages = pages if pages is not None else {
            "https://en.wikipedia.org/wiki/Eiffel_Tower": ("Eiffel Tower - Wikipedia", TOWER)
        }
        self.queries: list[str] = []
        self.fetched: list[str] = []
        self.offline = False
        self.days: dict[str, str] = {}  # when a page was last changed

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]:
        self.queries.append(query)
        if self.offline:
            raise OSError("ConnectError: the network is unreachable")
        return [{"href": url, "title": title, "body": text[:200]} for url, (title, text) in self.pages.items()]

    async def fetch(self, url: str) -> tuple[str, str]:
        self.fetched.append(url)
        title, text = self.pages[url]
        if not text:
            raise ValueError("The page could not be read.")
        return text, f"text/markdown; date={self.days[url]}" if url in self.days else "text/markdown"


def quoting(*facts: tuple[str, str]):
    """Facts as a model writes them: each with the passage that holds its quote."""

    def write(request: ProviderRequest) -> dict[str, Any]:
        text = " ".join(request.messages[-1]["content"].split())
        listed = []
        for fact, quote in facts:
            before = text.split(quote)[0]
            number = len(re.findall(r"<<<PASSAGE \d+", before)) or 1
            listed.append({"fact": fact, "passage": number, "quote": quote})
        return {"facts": listed}

    return write


class ResearchServer(JobServer):
    """The app with one research session."""

    def __init__(self, folder: Path, model: ResearchModel, web: FakeWeb) -> None:
        self.root = folder / "repo"
        self.root.mkdir(exist_ok=True)
        self.model = model
        self.web = web
        self.config = HarnessConfig(
            workspace_root=self.root, global_config_dir=folder / ".global", auto_index_graph=False
        )
        self.app = create_app(
            self.config, adapter_overrides={ProviderType.LM_STUDIO: model}, research_web=web
        )
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test", timeout=60
        )
        self.id = ""

    async def new_session(self, **more: Any) -> str:
        return await super().new_session(**{"research": True, **more})

    async def research(self) -> dict[str, Any] | None:
        return (await self.http.get(f"/sessions/{self.id}/research")).json()

    async def start(self, question: str, **more: Any) -> httpx.Response:
        return await self.http.post(f"/sessions/{self.id}/research", json={"question": question, **more})

    async def go_on(self, how: str = "continue") -> httpx.Response:
        return await self.http.post(f"/sessions/{self.id}/research/{how}", json={})
