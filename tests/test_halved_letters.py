"""Half of an emoji, or an old file name that is not UTF-8: neither may cost an answer, a message or a list of files."""

import json
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.finish_checks import FinishChecks
from harnass.letters import Joiner, cleaned_json, real_path, whole
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import build_openai_payload, stream_openai_chat
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import WorkspaceLayout
from tests.fakes.jobs import call

HALF = json.loads('"\\ud83d"')  # what json makes of the first half of an emoji


def test_halves_are_joined_or_marked() -> None:
    assert whole("plain") == "plain" and whole("schön 🚀") == "schön 🚀"
    assert whole("\ud83d\ude80") == "🚀"
    assert whole(f"a{HALF}b\udce9") == "a\ufffdb\ufffd"


def test_a_letter_that_comes_in_two_pieces() -> None:
    letters = Joiner()

    def said(text: str) -> str:
        return letters.read(f'{{"choices": [{{"delta": {{"content": "{text}"}}}}]}}')["choices"][0]["delta"]["content"]

    assert [said("go \\ud83d"), said("\\ude80 now"), said("\\ud83d"), said("x"), said("🚀")] == ["go ", "🚀 now", "", "\ufffdx", "🚀"]
    with pytest.raises(ValueError):
        letters.read("[DONE")


async def test_the_answer_of_a_service_that_cuts_letters() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert "�" in request.content.decode()
        pieces = [{"content": f"All done {HALF}"}, {"content": "\ude80"}, {"tool_calls": [{"index": 0, "function": {"arguments": f'{{"a": "{HALF}'}}]},
                  {"tool_calls": [{"index": 0, "function": {"arguments": '\ude80"}'}}]}]
        lines = [f"data: {json.dumps({'choices': [{'delta': piece}]})}\n\n" for piece in pieces]
        return httpx.Response(200, text="".join(lines), headers={"content-type": "text/event-stream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        asked = ProviderRequest("m", [{"role": "user", "content": f"cut {HALF}"}])
        chunks = [c async for c in stream_openai_chat(client, "http://engine/v1/chat/completions", {}, asked)]
    assert "".join(c.content_delta for c in chunks) == "All done 🚀"
    assert "".join(d["function"]["arguments"] for c in chunks for d in c.tool_call_deltas) == '{"a": "🚀"}'
    assert json.dumps(build_openai_payload(asked), ensure_ascii=False).encode()


def test_only_what_holds_a_half_is_written_again() -> None:
    plain = b'{"text":  "\\u00e9 \\\\u"}'
    assert cleaned_json(plain) is plain
    assert json.loads(cleaned_json(b'{"text": "\\ud83d\\ude80 \\ud83d", "n": 1.50}')) == {"text": "🚀 \ufffd", "n": 1.5}
    assert cleaned_json(b'{"\\ud83d": ') == b'{"\\ud83d": '


class _Model(BaseProviderAdapter):
    def __init__(self, *steps: ProviderStreamChunk) -> None:
        self.steps = list(steps)
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        yield self.steps.pop(0) if self.steps else ProviderStreamChunk(content_delta="ok")


async def _work(folder: Path, model: _Model, message: str) -> tuple[str, list[dict[str, Any]], httpx.Response]:
    """Send a message, and return the events, the saved messages and the list of files."""
    project = folder / "ws"
    project.mkdir(exist_ok=True)
    config = HarnessConfig(workspace_root=project, global_config_dir=folder / "g", auto_index_graph=False)
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: model})
    way = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=way, base_url="http://127.0.0.1", timeout=30) as page:
        made = {"workspace_root": str(project), "active_model_id": "google/gemma-4-26b-a4b-qat", "terminal_mode": "accept_edits"}
        session = (await page.post("/sessions", json=made)).json()["id"]
        said = json.dumps({"message": message})  # as the browser writes it
        events = await page.post(f"/sessions/{session}/chat", content=said, headers={"content-type": "application/json"})
        rows = (await page.get(f"/sessions/{session}/transcript")).json()["messages"]
        files = await page.get("/workspace/files", params={"workspace_root": str(project)})
    return events.text, [row["message"] for row in rows], files


async def test_a_message_and_an_answer_with_a_half(tmp_path: Path) -> None:
    model = _Model(ProviderStreamChunk(content_delta=f"Here it is. {HALF}", finish_reason="stop"))
    events, rows, _ = await _work(tmp_path, model, f"cut off {HALF}")
    assert "event: done" in events
    assert [row["content"] for row in rows] == ["cut off \ufffd", "Here it is. \ufffd"]


async def test_an_edit_with_a_half(tmp_path: Path) -> None:
    events, rows, _ = await _work(tmp_path, _Model(call("edit", path="note.txt", new=f"smile {HALF}")), "add a note")
    assert "event: done" in events
    assert (tmp_path / "ws/note.txt").read_text("utf-8") == "smile \ufffd"
    assert [row["role"] for row in rows] == ["user", "assistant", "tool", "assistant"]


_NOBODY = pytest.param("~nobody-here/x.py", marks=pytest.mark.skipif(sys.platform == "win32", reason="there, this is a folder beside your own"))


@pytest.mark.parametrize("path", ["a\x00b.py", _NOBODY, "x" * 5_000 + ".py"])
async def test_a_path_that_cannot_exist_is_only_a_failed_call(tmp_path: Path, path: str) -> None:
    events, rows, _ = await _work(tmp_path, _Model(call("edit", path=path, new="x = 1\n")), "add a file")
    assert "event: done" in events
    assert [row["role"] for row in rows] == ["user", "assistant", "tool", "assistant"] and rows[2]["content"].startswith("ERROR")


def test_an_impossible_name_that_is_only_noticed_when_the_file_is_opened(tmp_path: Path) -> None:
    """Windows takes the path itself without a word, so there the message still ended with an error."""
    checks = FinishChecks(HarnessConfig(), WorkspaceLayout(tmp_path, tmp_path / "g"), SimpleNamespace(id="s", created_at="2026-12-28T10:00:00+00:00"))  # type: ignore[arg-type]
    checks._name = lambda path: path  # type: ignore[method-assign]
    checks.before_edit("a\x00b.py")


@pytest.mark.skipif(sys.platform != "linux", reason="only here can a file have such a name")
async def test_a_file_name_from_an_old_archive(tmp_path: Path) -> None:
    (tmp_path / "ws").mkdir()
    odd = os.path.join(os.fsencode(tmp_path / "ws"), b"caf\xe9.py")
    with open(odd, "wb") as file:
        file.write(b"price = 3\n")
    model = _Model(call("read", path="."), call("read", path="caf\ufffd.py"))
    events, rows, files = await _work(tmp_path, model, "what is in this project?")
    assert "event: done" in events and len(model.requests) == 3
    assert "caf\ufffd.py" in rows[2]["content"] and "price = 3" in rows[4]["content"]
    assert files.json()["files"] == ["caf\ufffd.py"]
    assert os.fsencode(real_path(tmp_path / "ws", "caf\ufffd.py")) == odd
    with open(odd.replace(b"\xe9", b"\xe8"), "wb"):
        assert real_path(tmp_path / "ws", "caf\ufffd.py") == tmp_path / "ws/caf\ufffd.py"  # which of the two is not clear


async def test_what_no_name_and_no_number_can_be(tmp_path: Path) -> None:
    app = create_app(HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g", auto_index_graph=False))
    way = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=way, base_url="http://127.0.0.1") as page:
        for answer in (
            await page.post("/workspaces", json={"workspace_root": "/tmp/a\x00b"}),
            await page.post("/workspaces", json={"workspace_root": "x" * 300}),
            await page.delete(f"/memories/{10**30}"),
        ):
            assert answer.status_code in (404, 422) and "detail" in answer.json(), answer.text


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_a_page_that_goes_away_while_it_asks(tmp_path: Path, method: str) -> None:
    """Every such request was written down as an error of the app."""
    app = create_app(HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g", auto_index_graph=False), auth_token="t")
    headers = [(b"host", b"127.0.0.1"), (b"content-type", b"application/json"), (b"authorization", b"Bearer t")]
    scope = {
        "type": "http", "http_version": "1.1", "method": method, "path": "/sessions", "raw_path": b"/sessions", "query_string": b"",
        "root_path": "", "scheme": "http", "headers": headers, "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 1),
    }  # fmt: skip
    sent: list[Any] = []

    async def gone() -> dict[str, str]:
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        sent.append(message)

    async with app.router.lifespan_context(app):
        await app(scope, gone, send)
