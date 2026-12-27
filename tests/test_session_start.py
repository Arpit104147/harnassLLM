"""AGENTS.md and the map tool: decided once for a session, so that nothing has to be read again."""

import json
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.prompt import estimate_tokens
from harnass.engine.session_start import MAX_NOTES_CHARS, read_project_notes
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app


class _Engine(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta="Done.", finish_reason="stop")


class _App:
    """The server with a scripted engine and one Code session per call of `ask`."""

    def __init__(self, project: Path, **settings: object) -> None:
        self.engine = _Engine()
        self.cfg = HarnessConfig(workspace_root=project, global_config_dir=project.parent / ".global", **settings)
        self.app = create_app(self.cfg, adapter_overrides={ProviderType.LM_STUDIO: self.engine})

    async def __aenter__(self) -> "_App":
        self._life = self.app.router.lifespan_context(self.app)
        await self._life.__aenter__()
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://t")
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.http.aclose()
        await self._life.__aexit__(None, None, None)

    async def new_session(self, **options: object) -> str:
        return (await self.http.post("/sessions", json={"active_model_id": "m", **options})).json()["id"]

    async def ask(self, session: str, message: str = "hi") -> tuple[str, list[str]]:
        """Send a message and return the system prompt and the tools the model got."""
        answer = await self.http.post(f"/sessions/{session}/chat", json={"message": message})
        assert "event: done" in answer.text
        request = self.engine.requests[-1]
        return request.messages[0]["content"], [t["function"]["name"] for t in request.tools]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "shop"
    folder.mkdir()
    return folder


async def test_a_session_starts_with_the_projects_own_notes(project: Path) -> None:
    (project / "CLAUDE.md").write_text("Use tabs.\n")
    async with _App(project) as app:
        assert "[ABOUT THIS PROJECT, from CLAUDE.md]\nUse tabs." in (await app.ask(await app.new_session()))[0]
        (project / "AGENTS.md").write_text("Run make test.\n")
        prompt, _ = await app.ask(await app.new_session())
        assert "from AGENTS.md]\nRun make test." in prompt and "Use tabs" not in prompt
        chat, _ = await app.ask(await app.new_session(chat_only=True))
        assert "make test" not in chat

        shown = (await app.http.get("/workspace/prompts")).json()
        assert (shown["notes_file"], shown["notes"], shown["notes_shortened"]) == ("AGENTS.md", "Run make test.", False)
        assert 0 < shown["notes_tokens"] < 30
        await app.http.patch("/settings", json={"ignored_notes": [shown["workspace_root"]]})
        assert "make test" not in (await app.ask(await app.new_session()))[0]


async def test_the_start_of_the_prompt_stays_the_same_during_a_session(project: Path) -> None:
    """The engine reuses what it has read only up to the first difference."""
    (project / "AGENTS.md").write_text("Run make test.\n")
    async with _App(project, auto_index_graph=False) as app:
        session = await app.new_session()
        first = await app.ask(session)
        (project / "AGENTS.md").write_text("Run make check.\n")
        (project / "graphify-out").mkdir()
        (project / "graphify-out" / "graph.json").write_text('{"nodes": [], "links": []}')
        assert await app.ask(session, "and now?") == first
        assert first[1] == ["read", "edit", "search", "run", "explore"]
        # A new session sees both. So does this one after archiving, when all is read again anyway
        assert "make check" in (await app.ask(await app.new_session()))[0]
        await app.http.post(f"/sessions/{session}/checkpoint", json={})
        prompt, tools = await app.ask(session)
        assert "make check" in prompt and tools == ["read", "edit", "search", "run", "map", "explore"]


def test_long_notes_are_cut_at_a_line_and_say_so(project: Path) -> None:
    lines = [f"{n}. Keep rule number {n} in mind." for n in range(1, 2_000)]
    (project / "AGENTS.md").write_text("\n".join(lines))
    notes = read_project_notes(project)
    assert notes is not None and notes.shortened
    assert len(notes.text) <= MAX_NOTES_CHARS and notes.text.splitlines() == lines[: len(notes.text.splitlines())]
    assert notes.section.endswith("[The rest is in AGENTS.md. Read it if you need it.]")
    assert estimate_tokens(notes.section) < 650


def test_notes_never_come_from_a_private_place(project: Path) -> None:
    (project.parent / "diary.txt").write_text("private")
    (project / "AGENTS.md").symlink_to(project.parent / "diary.txt")
    assert read_project_notes(project) is None
    (project / ".env").write_text("KEY=1")
    (project / "CLAUDE.md").symlink_to(".env")
    assert read_project_notes(project) is None
    (project / "AGENTS.md").unlink()
    (project / "AGENTS.md").write_text("The key is sk-proj-1234567890abcdefghij\n")
    notes = read_project_notes(project)
    assert notes is not None and "sk-proj-1234567890" not in json.dumps(notes.model_dump())
