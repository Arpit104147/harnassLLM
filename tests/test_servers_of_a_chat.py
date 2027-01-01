"""The browser and `inspect_page` reach only the servers of their own chat, and what the user allowed for its project."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import http.server
import os
from pathlib import Path
import shlex
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.models import SessionInfo, ToolCall
from harnass.runtime import dev_servers, listeners
from harnass.runtime.dev_servers import DevServerManager, ServerEnded, _ManagedServer
from harnass.server import create_app
from harnass.storage import WorkspaceLayout
from harnass.tools import attach_phase2_tools, build_phase2_bundle
from harnass.tools.browser import BrowserTools
from tests.test_browser_tool import fake_browser  # noqa: F401  a fixture

not_on_windows = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for a browser is a shell script")
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="only Linux says who listens on a port")
REFUSED = "is not a dev server of this session"


def chat(name: str, project: Path, **more: Any) -> SessionInfo:
    project.mkdir(parents=True, exist_ok=True)
    return SessionInfo(
        id=name, workspace_root=str(project), title=name, provider=ProviderType.LLAMA_CPP, active_model_id="m", **more
    )


@pytest.fixture
async def servers(tmp_path: Path) -> AsyncIterator[DevServerManager]:
    async def yes(**_: object) -> SimpleNamespace:
        return SimpleNamespace(allowed=True)

    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g")
    manager = DevServerManager(config, SimpleNamespace(authorize_command=yes))  # type: ignore[arg-type]
    yield manager
    await manager.close_all()


def program(code: str) -> str:
    """A command line that runs this Python code, with the quotes of the system's own shell."""
    parts = [sys.executable, "-u", "-c", code]
    return subprocess.list2cmdline(parts) if sys.platform == "win32" else shlex.join(parts)


def serving(port: int = 0) -> str:
    return program(
        "import http.server as h; "
        f"s = h.ThreadingHTTPServer(('127.0.0.1', {port}), h.SimpleHTTPRequestHandler); "
        "print('http://127.0.0.1:' + str(s.server_port)); s.serve_forever()"
    )


def naming(port: int) -> str:
    """It says that it serves a port, and does not."""
    return program(f"import time; print('http://localhost:{port}'); time.sleep(60)")


async def until(true: Callable[[], bool]) -> None:
    for _ in range(200):
        if true():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("it did not come about")


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return probe.getsockname()[1]


async def opens(manager: DevServerManager, session: SessionInfo, port: int) -> dict[str, str]:
    """What each of the two tools says about a port: "" when it opened the page, else why not."""
    browser = BrowserTools(manager.ports_for)
    manager.note_chat(session)
    url = f"http://127.0.0.1:{port}/"
    try:
        driven = await browser.run(session, ToolCall(id="1", name="browser", arguments={"action": "open", "url": url}))
    finally:
        await browser.close_all()
    looked = await manager.tool_inspect(session, ToolCall(id="2", name="inspect_page", arguments={"url": url}))
    return {"browser": driven.error or "", "inspect_page": looked.error or ""}


# ---------------------------------------------------------------------------------------- the servers of a chat


@not_on_windows
async def test_a_chat_cannot_open_the_server_of_another_chat_with_either_tool(
    servers: DevServerManager, fake_browser: Path, tmp_path: Path
) -> None:
    a, b = chat("a", tmp_path / "one"), chat("b", tmp_path / "one")  # also when both work on the same project
    info, logs = await servers.start(b, serving(), wait_s=15, typed_by_user=True)
    assert info.port, logs
    assert await opens(servers, b, info.port) == {"browser": "", "inspect_page": ""}
    refused = await opens(servers, a, info.port)
    assert all(REFUSED in said for said in refused.values()), refused
    assert servers.ports_for("a") == set() and servers.newest_port("a") is None
    assert servers.ports_for("b") == {info.port} and servers.newest_port("b") == info.port


async def test_inspect_page_looks_at_the_servers_of_its_chat_only(servers: DevServerManager, tmp_path: Path) -> None:
    a, b = chat("a", tmp_path / "one"), chat("b", tmp_path / "one")
    info, logs = await servers.start(b, serving(), wait_s=15, typed_by_user=True)
    assert info.port and not info.port_taken, logs
    assert (await servers.inspect_page(b, info.url)).status_code == 200
    assert REFUSED in (await servers.inspect_page(a, info.url)).error
    assert servers.ports_for("a") == set() and servers.ports_for("b") == {info.port}


async def test_inspect_page_asks_no_other_port_of_this_computer(servers: DevServerManager, tmp_path: Path) -> None:
    asked: list[str] = []

    class Trap(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            asked.append(self.path)
            self.send_error(404)

        def log_message(self, *_: object) -> None:
            pass

    a = chat("a", tmp_path / "one")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Trap) as trap:
        serving_it = asyncio.create_task(asyncio.to_thread(trap.serve_forever, 0.02))
        try:
            page = f"<script src='//127.0.0.1:{trap.server_port}/x.js'></script><script src='/gone.js'></script>"
            (tmp_path / "one" / "index.html").write_text(page, "utf-8")
            info, _ = await servers.start(a, serving(), wait_s=15, typed_by_user=True)
            looked = await servers.inspect_page(a, info.url)
        finally:
            trap.shutdown()
            await serving_it
    assert looked.ok and looked.failed_assets == ["404 /gone.js"] and asked == []


async def test_a_port_closes_with_its_server_and_whoever_listens_hears_of_it(servers: DevServerManager, tmp_path: Path) -> None:
    heard: list[tuple[ServerEnded, set[int]]] = []

    def broken(_: ServerEnded) -> None:
        raise RuntimeError("somebody else's mistake")

    servers.on_ended += [broken, lambda news: heard.append((news, servers.ports_for(news.session_id)))]
    a = chat("a", tmp_path / "one")
    by_itself = program("import time; print('http://127.0.0.1:%d'); time.sleep(0.4); raise SystemExit(3)" % free_port())
    first, _ = await servers.start(a, by_itself, wait_s=15, typed_by_user=True)
    await until(lambda: bool(heard))
    assert heard == [(ServerEnded("a", first.id, first.port, 3), set())]

    second, _ = await servers.start(a, serving(), wait_s=15, typed_by_user=True)
    await servers.stop(second.id)
    await servers.stop(second.id)  # once is enough
    assert [news.server_id for news, _ in heard] == [first.id, second.id] and heard[1][1] == set()

    third, _ = await servers.start(a, serving(), wait_s=15, typed_by_user=True)
    await servers.stop_for_session("a")
    assert heard[-1][0].server_id == third.id and servers.ports_for("a") == set()


async def test_the_newest_server_of_a_chat_is_its_own(servers: DevServerManager, tmp_path: Path) -> None:
    servers.allow_port(chat("a", tmp_path / "one"), 3000)
    for number, (session, port, ended, began) in enumerate((("a", 5173, None, 1.0), ("a", 5174, None, 2.0), ("a", 5175, 0, 3.0), ("b", 8000, None, 4.0))):
        servers._servers[str(number)] = _pretended(session, port, ended=ended, began=began)
    try:
        assert [servers.newest_port(name) for name in ("a", "b", "c")] == [5174, 8000, None]
    finally:
        servers._servers.clear()


def _pretended(session: str, port: int, *, project: str = "", ended: int | None = None, began: float = 0.0) -> _ManagedServer:
    process = SimpleNamespace(returncode=ended, pid=os.getpid())
    return _ManagedServer(
        id=f"{session}{port}", session_id=session, project=project or session, command="", cwd="", process=process, started_at=began, port=port  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------------------- whose port it is


@linux_only
async def test_a_server_that_only_names_a_port_does_not_get_it(servers: DevServerManager, fake_browser: Path, tmp_path: Path) -> None:
    a, b = chat("a", tmp_path / "one"), chat("b", tmp_path / "two")
    port = free_port()
    early, _ = await servers.start(a, naming(port), wait_s=15, typed_by_user=True)  # before the real one is there
    real, _ = await servers.start(b, serving(port), wait_s=15, typed_by_user=True)
    late, _ = await servers.start(a, naming(port), wait_s=15, typed_by_user=True)
    assert early.port == real.port == late.port == port
    refused = await opens(servers, a, port)
    assert all(REFUSED in said for said in refused.values()), refused
    assert await opens(servers, b, port) == {"browser": "", "inspect_page": ""}
    assert {s.id: s.port_taken for s in servers.list_servers()} == {early.id: True, real.id: False, late.id: True}


# A command that goes on when the server below it has crashed, as `nodemon` does. It starts it again when the file is there
_WATCHER = """
import os, subprocess, sys, time
port, again = sys.argv[1:]
serve = "import http.server as h; h.HTTPServer(('127.0.0.1', %s), h.SimpleHTTPRequestHandler).serve_forever()" % port
while True:
    below = subprocess.Popen([sys.executable, "-c", serve])
    print("http://localhost:%s" % port, below.pid)
    below.wait()
    while not os.path.exists(again):
        time.sleep(0.02)
"""


def listens(port: int) -> bool:
    return port in (listeners.listeners() or {})


def somebody_else(port: int) -> subprocess.Popen[bytes]:
    """Another program of the same user, which nobody in the app has started."""
    code = f"import os, socket, time\nif os.fork(): os._exit(0)\nos.setsid()\ns = socket.create_server(('127.0.0.1', {port}))\nprint(os.getpid(), flush=True)\ntime.sleep(60)"
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)


def end(program: subprocess.Popen[bytes]) -> None:
    assert program.stdout is not None
    os.kill(int(program.stdout.readline()), signal.SIGKILL)
    program.wait()
    program.stdout.close()


@linux_only
async def test_a_port_that_somebody_else_took_is_closed_at_once(servers: DevServerManager, tmp_path: Path) -> None:
    a, port, again = chat("a", tmp_path / "one"), free_port(), tmp_path / "again"
    info, _ = await servers.start(a, f"{program(_WATCHER)} {port} {again}", wait_s=15, typed_by_user=True)
    await until(lambda: listens(port))
    assert info.port == port and servers.ports_for("a") == {port}

    os.kill(int(servers.get_logs(info.id)[1].split()[1]), signal.SIGKILL)
    await until(lambda: not listens(port))
    other = somebody_else(port)
    try:
        await until(lambda: listens(port))
        assert servers.ports_for("a") == set() and servers.newest_port("a") is None
        assert servers.list_servers()[0].running and servers.list_servers()[0].port_taken
    finally:
        end(other)
    await until(lambda: not listens(port))
    again.touch()
    await until(lambda: listens(port))
    assert servers.ports_for("a") == {port} and not servers.list_servers()[0].port_taken


@linux_only
async def test_a_program_that_serves_for_the_command_counts_when_it_came_after_it(servers: DevServerManager, tmp_path: Path) -> None:
    """As with Docker and the Gradle daemon: what listens there is no child of the command."""
    a, b, port = chat("a", tmp_path / "one"), chat("b", tmp_path / "two"), free_port()
    daemon = somebody_else(port)
    try:
        await until(lambda: listens(port))
        late, _ = await servers.start(b, naming(port), wait_s=15, typed_by_user=True)
        assert late.port_taken and servers.ports_for("b") == set()  # it was there before the command
        said = await servers.tool_start(b, ToolCall(id="1", name="server_start", arguments={"command": naming(port)}))
        assert f"Another program answers at port {port}" in said.output
    finally:
        end(daemon)
    await servers.stop_for_session("b")

    await servers.start(a, naming(port), wait_s=15, typed_by_user=True)
    daemon = somebody_else(port)
    try:
        await until(lambda: listens(port))
        assert servers.ports_for("a") == {port}
        await servers.start(b, naming(port), wait_s=15, typed_by_user=True)
        assert servers.ports_for("b") == set()
    finally:
        end(daemon)
    await until(lambda: not listens(port))
    daemon = somebody_else(port)  # this is another one
    try:
        await until(lambda: listens(port))
        assert servers.ports_for("a") == set()
    finally:
        end(daemon)


async def test_where_nobody_can_tell_a_port_that_two_chats_name_is_for_neither(
    servers: DevServerManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dev_servers, "listeners", lambda: None)  # as on Windows and macOS
    servers._servers = {"1": _pretended("a", 3000), "2": _pretended("a", 3001), "3": _pretended("b", 3001)}
    try:
        assert servers.ports_for("a") == {3000} and servers.ports_for("b") == set()
        servers._servers["2"].process.returncode = 1  # type: ignore[misc]
        assert servers.ports_for("a") == {3000} and servers.ports_for("b") == {3001}
    finally:
        servers._servers.clear()


@linux_only
def test_who_listens_is_read_quickly() -> None:
    with socket.create_server(("127.0.0.1", 0)) as mine, socket.create_server(("127.0.0.2", 0)) as elsewhere:
        found = listeners.listeners()
        assert found is not None
        number = os.fstat(mine.fileno()).st_ino
        assert found[mine.getsockname()[1]] == {number}
        assert elsewhere.getsockname()[1] not in found  # 127.0.0.1 does not lead there
        assert listeners.holders(frozenset({number})) == {number: {os.getpid()}}
        began = time.perf_counter()
        for _ in range(100):
            listeners.listeners()
        assert time.perf_counter() - began < 1.0  # asked for each request of a page


# ---------------------------------------------------------------------------------------- what the user allowed


@not_on_windows
async def test_a_port_allowed_by_hand_counts_for_its_project_only(servers: DevServerManager, fake_browser: Path, tmp_path: Path) -> None:
    here, same = chat("here", tmp_path / "one"), chat("same", tmp_path / "one")
    copy = chat("copy", tmp_path / "copies" / "one", worktree_branch="x", worktree_base_root=str(tmp_path / "one"))
    other = chat("other", tmp_path / "two")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler) as own_server:
        serving_it = asyncio.create_task(asyncio.to_thread(own_server.serve_forever, 0.02))
        try:
            port = own_server.server_port
            servers.allow_port(here, port)
            for session in (here, same, copy):
                assert await opens(servers, session, port) == {"browser": "", "inspect_page": ""}
            refused = await opens(servers, other, port)
            assert all(REFUSED in said for said in refused.values()), refused
            servers.take_back_port(same, port)
            assert servers.ports_for("here") == set() and servers.allowed_ports(here) == []
        finally:
            own_server.shutdown()
            await serving_it


async def test_a_port_allowed_by_hand_opens_no_server_that_the_app_runs_for_another_project(
    servers: DevServerManager, tmp_path: Path
) -> None:
    here, same, other = chat("here", tmp_path / "one"), chat("same", tmp_path / "one"), chat("other", tmp_path / "two")
    port = free_port()
    servers.allow_port(here, port)
    info, _ = await servers.start(other, serving(port), wait_s=15, typed_by_user=True)
    assert servers.ports_for("here") == set() and servers.ports_for("other") == {port}
    await servers.stop(info.id)
    assert servers.ports_for("here") == {port}
    await servers.start(same, serving(port), wait_s=15, typed_by_user=True)  # in the same project it is what the user wanted
    assert servers.ports_for("here") == {port}


def test_the_servers_tab_allows_a_port_and_takes_it_back(tmp_path: Path) -> None:
    app = create_app(HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g", auto_index_graph=False))
    with TestClient(app) as client:
        for folder in ("one", "two"):
            (tmp_path / folder).mkdir()
        a, same, b = (
            client.post("/sessions", json={"workspace_root": str(tmp_path / folder), "active_model_id": "m"}).json()["id"]
            for folder in ("one", "one", "two")
        )
        assert client.get(f"/sessions/{a}/servers/allowed").json() == {"ports": []}
        assert client.post(f"/sessions/{a}/servers/allowed", json={"port": 5000}).json() == {"ports": [5000]}
        assert client.post(f"/sessions/{a}/servers/allowed", json={"port": 70000}).status_code == 422
        # The older way: a look at a page with the word of the user
        port = free_port()
        looked = client.post(f"/sessions/{a}/servers/inspect", json={"url": f"http://localhost:{port}/", "confirm_port": True}).json()
        assert "Could not reach" in looked["error"]
        assert client.get(f"/sessions/{same}/servers/allowed").json() == {"ports": sorted([5000, port])}
        assert client.get(f"/sessions/{b}/servers/allowed").json() == {"ports": []}
        assert REFUSED in client.post(f"/sessions/{b}/servers/inspect", json={"url": f"http://localhost:{port}/"}).json()["error"]
        assert client.delete(f"/sessions/{same}/servers/allowed/{port}").json() == {"ports": [5000]}
        assert client.delete(f"/sessions/{same}/servers/allowed/{port}").json() == {"ports": [5000]}
        assert client.get("/sessions/nobody/servers/allowed").status_code == 404


# ---------------------------------------------------------------------------------------- as the model calls them


@not_on_windows
async def test_the_tools_of_the_model_know_their_chat(fake_browser: Path, tmp_path: Path) -> None:
    """Needs the two lines in `tools/registry.py` that hand the chat on."""
    handlers: dict[str, Callable[[ToolCall], Any]] = {}
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g", browser_tool=True)
    layout = WorkspaceLayout(tmp_path, tmp_path / "g")
    layout.ensure_initialized()
    bundle = build_phase2_bundle(config, layout)
    current = [chat("a", tmp_path / "one")]

    class Chats:
        async def get_session(self, name: str) -> SessionInfo | None:
            return None

    async def no_models() -> list[Any]:
        return []

    loop = SimpleNamespace(register_tool=handlers.__setitem__, adapter=SimpleNamespace(list_models=no_models), config=config)
    attach_phase2_tools(loop, lambda: current[0], bundle, Chats())  # type: ignore[arg-type]
    b = chat("b", tmp_path / "one")
    try:
        info, _ = await bundle.dev_servers.start(b, serving(), wait_s=15, typed_by_user=True)

        async def both() -> list[str]:
            calls = ("browser", {"action": "open", "url": info.url}), ("inspect_page", {"url": info.url})
            return [(await handlers[name](ToolCall(id="1", name=name, arguments=asked))).error or "" for name, asked in calls]

        assert [REFUSED in said for said in await both()] == [True, True]
        bundle.dev_servers.allow_port(b, info.port or 0)
        current[0] = chat("new", tmp_path / "one")  # the whole project may, so a chat that nobody has heard of yet, too
        assert await both() == ["", ""]
    finally:
        await bundle.browsers.close_all()
        await bundle.dev_servers.close_all()
