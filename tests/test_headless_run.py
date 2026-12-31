"""The headless run: what it asks a server for, and the file with its steps in the format of Harbor."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any

import httpx
import pytest

import harnass
from harnass.config import HarnessConfig
from harnass.engine.atif import AtifLog
from harnass.providers import openai_compat
from harnass.providers.base import ProviderError, ProviderRequest
from harnass.providers.openai_compat import OpenAICompatAdapter

_ANSWER = 'data: {"choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n'


def _adapter(answer: Callable[[httpx.Request], httpx.Response], **settings: Any) -> OpenAICompatAdapter:
    config = HarnessConfig(custom_url="http://server/v1", custom_api_key="k", **settings)
    return OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(answer)))


async def _ask(adapter: OpenAICompatAdapter) -> str:
    request = ProviderRequest(
        model_id="m", messages=[{"role": "user", "content": "hi"}], extra_body={"chat_template_kwargs": {"x": 1}}
    )
    return "".join([chunk.content_delta async for chunk in adapter.stream_chat(request)])


async def test_a_foreign_server_only_gets_what_every_server_knows() -> None:
    seen: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=_ANSWER)

    assert await _ask(_adapter(answer, plain_server=True, reasoning_effort="max")) == "Hi"
    assert await _ask(_adapter(answer, plain_server=True, temperature=0.7)) == "Hi"
    assert await _ask(_adapter(answer)) == "Hi"
    unusual = {"temperature", "top_p", "cache_prompt", "chat_template_kwargs", "reasoning_effort"}
    assert [{k: v for k, v in body.items() if k in unusual} for body in seen] == [
        {"reasoning_effort": "max"},
        {"temperature": 0.7},
        # In the app, everything stays as it was
        {"temperature": 0.2, "top_p": 0.95, "cache_prompt": True, "chat_template_kwargs": {"x": 1}},
    ]
    assert await _adapter(answer, plain_server=True).count_tokens(ProviderRequest(model_id="m", messages=[])) is None
    assert len(seen) == 3  # nobody was asked to count


@pytest.mark.parametrize(
    ("answers", "plain", "tries"),
    [([503, 429, 200], True, 3), ([400, 200], True, 1), ([503, 200], False, 1), ([503] * 9, True, 6)],
)
async def test_a_busy_server_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, answers: list[int], plain: bool, tries: int
) -> None:
    monkeypatch.setattr(openai_compat, "_WAITS", (0, 0, 0, 0, 0))
    asked: list[int] = []

    def answer(_: httpx.Request) -> httpx.Response:
        asked.append(answers[len(asked)])
        return httpx.Response(asked[-1], text=_ANSWER if asked[-1] == 200 else "no")

    adapter = _adapter(answer, plain_server=plain)
    if answers[tries - 1] == 200:
        assert await _ask(adapter) == "Hi"
    else:
        with pytest.raises(ProviderError):
            await _ask(adapter)
    assert len(asked) == tries


def _check(run: dict[str, Any]) -> None:
    """The rules of Harbor for ATIF 1.8, as far as this app can break them."""
    assert set(run) == {"schema_version", "session_id", "agent", "steps", "final_metrics", "extra"}
    assert run["schema_version"] == "ATIF-v1.8"
    assert run["agent"]["version"] == harnass.__version__
    assert [s["step_id"] for s in run["steps"]] == list(range(1, len(run["steps"]) + 1))
    for step in run["steps"]:
        assert step["source"] in ("system", "user", "agent") and isinstance(step["message"], str)
        if step["source"] != "agent":
            assert set(step) == {"step_id", "source", "message", "timestamp"}
        if step.get("llm_call_count") == 0:
            assert "metrics" not in step and "reasoning_content" not in step
        called = {c["tool_call_id"] for c in step.get("tool_calls", [])}
        assert {r["source_call_id"] for r in step.get("observation", {"results": []})["results"]} <= called


def test_the_steps_of_a_run(tmp_path: Path) -> None:
    log = AtifLog(tmp_path / "logs" / "trajectory.json", task="Fix it.", model="m", effort="high")
    for kind, data in [
        ("tool_call", {"id": "earlier", "name": "recall", "arguments": {}}),
        ("tool_result", {"tool_call_id": "earlier", "output": "seen before"}),
        ("thinking_delta", {"delta": "Let me "}),
        ("thinking_delta", {"delta": "look."}),
        ("content_delta", {"delta": '{"name": "read"'}),
        ("content_recalled", {}),
        ("telemetry", {"prompt_tokens": 100, "completion_tokens": 7}),
        ("tool_call", {"id": "a", "name": "read", "arguments": {"path": "x.py"}}),
        ("tool_call", {"id": "b", "name": "run", "arguments": {"command": "ls"}}),
        ("tool_result", {"tool_call_id": "b", "output": "x.py", "error": None}),
        ("tool_result", {"tool_call_id": "a", "output": "", "error": "No such file"}),
        ("content_delta", {"delta": "Done."}),
        ("telemetry", {"prompt_tokens": 150, "completion_tokens": 3}),
        ("verify_nudge", {"files": ["x.py"]}),
        ("done", {}),
    ]:
        log.see(kind, data)
    log.save()
    run = json.loads((tmp_path / "logs" / "trajectory.json").read_text(encoding="utf-8"))
    _check(run)
    assert [s["source"] for s in run["steps"]] == ["user", "agent", "agent", "agent", "system"]
    reply = run["steps"][2]
    assert (reply["message"], reply["reasoning_content"], reply["reasoning_effort"]) == ("", "Let me look.", "high")
    assert [r["content"] for r in reply["observation"]["results"]] == ["x.py", "No such file"]
    total = {"total_prompt_tokens": 250, "total_completion_tokens": 10, "total_steps": 5}
    assert run["final_metrics"] == {**total, "extra": {"largest_prompt_tokens": 150}}
    assert [p.name for p in (tmp_path / "logs").iterdir()] == ["trajectory.json"]


@pytest.fixture
def slow_server() -> Iterator[str]:
    """Asks for one command, and then never answers again."""

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if any(m["role"] == "tool" for m in body["messages"]):
                self.wfile.write(b'data: {"choices": [{"index": 0, "delta": {"content": "Hm"}}]}\n\n')
                self.wfile.flush()
                done.wait(30)
                return
            call = {"index": 0, "id": "c1", "type": "function", "function": {"name": "run", "arguments": '{"command": "echo 5"}'}}
            event = {"choices": [{"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}]}
            self.wfile.write(f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode())

    done = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    done.set()
    server.shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such signal")
def test_a_run_that_is_stopped_leaves_its_steps(tmp_path: Path, slow_server: str) -> None:
    """The time limit of a task ends the run like this, and without the file nobody can look at it."""
    log = tmp_path / "logs" / "trajectory.json"
    (tmp_path / "task").mkdir()
    command = [sys.executable, "-m", "harnass", "run", "--full-access", "--benchmark-mode", "--no-graph", "--base-url", slow_server]
    command += ["--model", "m", "--effort", "max", "--workspace", str(tmp_path / "task"), "--prompt", "Say 5", "--atif", str(log)]
    env = {**os.environ, "HARNASS_CONFIG_DIR": str(tmp_path / "config"), "HOME": str(tmp_path)}
    run = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
    assert run.stdout
    seen = ""
    end = time.monotonic() + 40
    while "Hm" not in seen and time.monotonic() < end:
        seen += run.stdout.read(1)
    run.send_signal(signal.SIGTERM)
    assert run.wait(timeout=20) == 2, seen
    steps = json.loads(log.read_text(encoding="utf-8"))
    _check(steps)
    assert steps["steps"][0]["message"] == "Say 5"
    assert "5" in steps["steps"][1]["observation"]["results"][0]["content"]
    assert steps["extra"] == {"ended": "aborted", "exit_code": 2}
    assert list((tmp_path / "task").iterdir()) == []  # the folder holds the work and nothing else


def test_a_run_says_when_auto_chooses_no_effort(tmp_path: Path) -> None:
    """A plain server is only told an effort that the user named, and with Auto it once was silent about that."""
    seen: list[dict[str, Any]] = []

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def do_POST(self) -> None:
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_ANSWER.encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "task").mkdir()
    command = [sys.executable, "-m", "harnass", "run", "--no-graph", "--base-url", f"http://127.0.0.1:{server.server_port}/v1", "--model", "m"]
    command += ["--workspace", str(tmp_path / "task"), "--prompt", "Say hi"]
    env = {**os.environ, "HARNASS_CONFIG_DIR": str(tmp_path / "config"), "HOME": str(tmp_path)}
    try:
        said = {
            effort: subprocess.run([*command, "--effort", effort], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=True).stderr
            for effort in ("auto", "high")
        }
    finally:
        server.shutdown()
    assert "gets no effort" in said["auto"] and "--think" in said["auto"] and "gets no effort" not in said["high"]
    assert [body.get("reasoning_effort") for body in seen] == [None, "high"]
