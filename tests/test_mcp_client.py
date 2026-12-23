"""The MCP client: old and new servers, programs and addresses, and everything that can go wrong."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from harnass.tools import mcp_client
from harnass.tools.mcp_client import (
    NEWEST,
    AddressLink,
    McpConnection,
    McpError,
    McpForgotten,
    ProgramLink,
    mirrored_arguments,
)
from tests.fakes import mcp_server
from tests.fakes.mcp_http import HttpServer


def _program(*words: str, notes: deque[str] | None = None, **environment: object) -> ProgramLink:
    values = {"PATH": os.environ["PATH"], **{k: str(v) for k, v in environment.items()}}
    return ProgramLink([sys.executable, mcp_server.__file__, *words], values, deque() if notes is None else notes)


def _address(url: str, **headers: str) -> AddressLink:
    return AddressLink(url, headers, deque())


@asynccontextmanager
async def _open(link: ProgramLink | AddressLink, protocol: str = "") -> AsyncIterator[McpConnection]:
    connection = McpConnection(link, protocol)
    try:
        await connection.open()
        yield connection
    finally:
        await connection.close()


def _text(result: dict) -> str:
    return result["content"][0]["text"]


def _is_gone(pid: int) -> bool:
    """Whether a program ended. One that nobody has picked up yet counts as ended."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return True


async def _until(check: Callable[[], bool], within_s: float = 5) -> None:
    async with asyncio.timeout(within_s):
        while not check():
            await asyncio.sleep(0.03)


@pytest.mark.parametrize(
    ("words", "protocol"),
    [
        ("", "2025-11-25"),
        ("noisy", "2025-11-25"),
        ("quiet", "2025-11-25"),
        ("ends-on-probe", "2025-11-25"),
        ("asks-back", "2025-11-25"),
        ("new", NEWEST),
        ("new noisy", NEWEST),
    ],
)
async def test_old_and_new_programs_are_understood(words: str, protocol: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_client, "_PROBE_S", 0.6)
    async with _open(_program(*words.split())) as server:
        assert server.protocol == protocol
        assert [t["name"] for t in await server.list_tools()][:2] == ["add", "write_note"]
        results = await asyncio.gather(*(server.call_tool("add", {"a": n, "b": 1}, {}) for n in range(8)))
        assert [_text(r) for r in results] == [str(n + 1) for n in range(8)]


@pytest.mark.parametrize("words", ["", "streams", "new", "new streams"])
async def test_old_and_new_addresses_are_understood(words: str) -> None:
    with HttpServer(*words.split(), key="k-123") as http:
        async with _open(_address(http.url, Authorization="Bearer k-123")) as server:
            assert server.protocol == (NEWEST if "new" in words else "2025-11-25")
            assert len(await server.list_tools()) == len(mcp_server.TOOLS)
            assert _text(await server.call_tool("add", {"a": 2, "b": 3}, {})) == "5"
        last = http.talk.received[-1]
        assert last["method"] == ("tools/call" if "new" in words else "DELETE")  # an old one hears a goodbye


async def test_a_server_that_was_updated_or_changed_its_mind_is_found_again() -> None:
    async with _open(_program("new"), protocol="2025-06-18") as server:
        assert server.protocol == NEWEST
    async with _open(_program(), protocol=NEWEST) as server:
        assert server.protocol == "2025-11-25"


async def test_long_lists_come_in_pages_and_never_without_end(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _open(_program("many")) as server:
        tools = await server.list_tools()
        assert len(tools) == len({t["name"] for t in tools}) == 100 + len(mcp_server.TOOLS)

        async def _same_page(*_: object, **__: object) -> dict:
            return {"tools": [{"name": "a"}, "nonsense"], "nextCursor": "again"}

        monkeypatch.setattr(server, "_ask", _same_page)
        assert len(await server.list_tools()) == 2


@pytest.mark.parametrize(
    ("words", "problem"),
    [
        ("fails", "The program ended by itself (code 1): Error: the folder /nowhere does not exist"),
        ("never-answers", "It did not answer within 0 seconds."),
        ("floods", "It writes a lot of text that is not MCP. Is this the right program?"),
    ],
)
async def test_a_program_that_does_not_work_is_explained(
    words: str, problem: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(mcp_client, "_PROBE_S", 0.2)
    monkeypatch.setattr(mcp_client, "_START_S", 0.3 if words == "never-answers" else 20)
    with pytest.raises(McpError) as error:
        async with _open(_program(words, MCP_PIDS=tmp_path / "pids")):
            pass
    assert str(error.value) == problem
    assert all(map(_is_gone, map(int, (tmp_path / "pids").read_text().split())))


async def test_a_program_that_is_not_there_is_explained() -> None:
    for command, words in ((["npx", "-y", "x"], "It comes with Node.js."), (["/no/such/thing"], "was not found")):
        with pytest.raises(McpError, match=words):
            await ProgramLink(command, {"PATH": "/nowhere", "HOME": "/nowhere"}, deque()).open()


async def test_programs_are_found_where_installers_put_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Apps from the start menu do not know the search path of the terminal."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for version in ("v9.1.0", "v22.3.1", "v18.0.0"):
        folder = tmp_path / ".nvm/versions/node" / version / "bin"
        folder.mkdir(parents=True)
        (folder / "some-mcp").write_text(f"#!/bin/sh\necho {version} >&2\n")
        (folder / "some-mcp").chmod(0o755)
    notes: deque[str] = deque()
    link = ProgramLink(["some-mcp"], {"PATH": "/usr/bin:/bin"}, notes)
    await link.open()
    await _until(lambda: not link.alive)
    assert list(notes) == ["v22.3.1"]
    await link.close()


async def test_a_program_that_is_only_an_echo_does_not_go_on_forever() -> None:
    with pytest.raises(McpError):
        async with _open(ProgramLink(["cat"], {"PATH": os.environ["PATH"]}, deque())):
            pass


async def test_problems_in_the_middle_reach_only_who_waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = tmp_path / "log"
    async with _open(_program(MCP_LOG=log)) as server:
        with pytest.raises(McpError, match="cannot read"):
            await server.call_tool("broken", {}, {})
        with pytest.raises(McpError, match="Unknown: tools/call nope"):
            await server.call_tool("nope", {}, {})

        monkeypatch.setattr(mcp_client, "_CALL_S", 0.2)
        with pytest.raises(McpError, match="did not answer"):
            await server.call_tool("wait", {"seconds": 1}, {})
        monkeypatch.setattr(mcp_client, "_CALL_S", 20)
        stopped = asyncio.create_task(server.call_tool("wait", {"seconds": 1}, {}))
        await asyncio.sleep(0.1)
        stopped.cancel()
        await asyncio.wait({stopped})

        def _cancelled() -> list[int]:
            messages = [json.loads(line) for line in log.read_text().splitlines()]
            calls = {m["id"]: m["params"]["name"] for m in messages if m["method"] == "tools/call"}
            ids = [m["params"]["requestId"] for m in messages if m["method"] == "notifications/cancelled"]
            return [n for n in ids if calls.get(n) == "wait"]

        await _until(lambda: len(_cancelled()) == 2)
        assert _text(await server.call_tool("add", {"a": 1, "b": 1}, {})) == "2"

        crash = "The program ended by itself \\(code 7\\): Error: the disk is on fire"
        waiting = asyncio.create_task(server.call_tool("wait", {"seconds": 5}, {}))
        await asyncio.sleep(0.05)
        with pytest.raises(McpError, match=crash):
            await server.call_tool("crash", {}, {})
        with pytest.raises(McpError, match=crash):
            await waiting
        assert not server.link.alive
        with pytest.raises(McpError, match=crash):
            await server.call_tool("add", {"a": 1, "b": 1}, {})


async def test_an_answer_without_end_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_client, "_MAX_ANSWER_BYTES", 20_000)
    async with _open(_program()) as server:
        with pytest.raises(McpError, match="far too long"):
            await server.call_tool("long", {}, {})
        assert _text(await server.call_tool("add", {"a": 1, "b": 1}, {})) == "2"
    for words in ("new", "streams"):
        with HttpServer(words) as http:
            async with _open(_address(http.url)) as server:
                with pytest.raises(McpError, match="far too long"):
                    await server.call_tool("long", {}, {})


@pytest.mark.parametrize(
    ("path", "problem"),
    [
        ("/other", "There is no MCP server at this address (HTTP 404)."),
        ("/old/sse", "There is no MCP server at this address (HTTP 404). It looks like an address for the old"),
        ("/page", "There is no MCP server at this address (HTTP 200)."),
        ("/elsewhere", "The address leads to another place: http://example.invalid/mcp Enter that one"),
        ("/mcp", "The server wants a key, or does not accept this one. Add the key as a header"),
    ],
)
async def test_a_wrong_address_is_explained(path: str, problem: str) -> None:
    with HttpServer(key="right") as http:
        with pytest.raises(McpError) as error:
            async with _open(_address(http.url.replace("/mcp", path), Authorization="Bearer wrong-key")):
                pass
    assert str(error.value).startswith(problem)
    assert "wrong-key" not in str(error.value)


async def test_an_address_that_is_not_there_or_not_allowed_is_explained() -> None:
    with HttpServer() as http:
        url = http.url
    with pytest.raises(McpError, match="cannot be reached"):
        async with _open(_address(url)):
            pass
    with HttpServer() as http:
        for key in ("line\nbreak-key", "schlüssel-key"):
            with pytest.raises(McpError, match="characters that are not allowed") as error:
                async with _open(_address(http.url, Authorization=key)):
                    pass
            assert "-key" not in repr(error.value) and error.value.__cause__ is None


async def test_a_server_that_moved_or_forgot_the_connection() -> None:
    with HttpServer() as http:
        async with _open(_address(http.url.replace("/mcp", "/moved"))) as server:
            assert _text(await server.call_tool("add", {"a": 1, "b": 1}, {})) == "2"
            http.sessions += 1  # it was started again and knows nothing of this connection
            with pytest.raises(McpForgotten):
                await server.call_tool("add", {"a": 1, "b": 1}, {})
            assert not server.link.alive
    with HttpServer("says-400") as http:
        async with _open(_address(http.url)) as server:
            http.sessions += 1
            with pytest.raises(McpForgotten):
                await server.call_tool("add", {"a": 1, "b": 1}, {})


async def test_arguments_travel_in_headers_too_when_a_server_wants_that() -> None:
    schema = {
        "type": "object",
        "properties": {
            "region": {"type": "string", "x-mcp-header": "Region"},
            "page": {"type": "object", "properties": {"size": {"type": "integer", "x-mcp-header": "Size"}}},
        },
    }
    mirrored = mirrored_arguments(schema)
    assert mirrored == {"Region": ["region"], "Size": ["page", "size"]}
    with HttpServer("new") as http:
        async with _open(_address(http.url)) as server:
            await server.call_tool("add", {"a": 1, "b": 1, "region": "Köln", "page": {"size": 5}}, mirrored)
            await server.call_tool("add", {"a": 1, "b": 1, "region": "us-west1"}, mirrored)
    first, second = (m["headers"] for m in http.talk.received[-2:])
    assert (first["mcp-param-region"], first["mcp-param-size"]) == ("=?base64?S8O2bG4=?=", "5")
    assert second["mcp-param-region"] == "us-west1" and "mcp-param-size" not in second
    for wrong in (
        {"properties": {"a": {"type": "number", "x-mcp-header": "A"}}},
        {"properties": {"a": {"type": "string", "x-mcp-header": "A B"}}},
        {"properties": {"a": {"type": "string", "x-mcp-header": "A"}, "b": {"type": "string", "x-mcp-header": "a"}}},
        {"properties": {"a": {"type": "array", "items": {"type": "string", "x-mcp-header": "A"}}}},
    ):
        with pytest.raises(ValueError):
            mirrored_arguments(wrong)


async def test_closing_ends_a_program_at_once_and_a_stubborn_one_soon(tmp_path: Path) -> None:
    async def _seconds_to_close(*words: str) -> float:
        pids = tmp_path / f"pids{len(words)}"
        link = _program(*words, MCP_PIDS=pids)
        connection = McpConnection(link)
        await connection.open()
        await _until(lambda: len(pids.read_text().split()) == 1 + len(words))
        began = time.monotonic()
        await connection.close()
        took = time.monotonic() - began
        await _until(lambda: all(map(_is_gone, map(int, pids.read_text().split()))), within_s=0.5)
        return took

    assert await _seconds_to_close() < 1
    assert await _seconds_to_close("stubborn") < 6


async def test_a_crash_is_noticed_although_a_child_goes_on(tmp_path: Path) -> None:
    pids = tmp_path / "pids"
    async with _open(_program("stubborn", MCP_PIDS=pids)) as server:
        await _until(lambda: len(pids.read_text().split()) == 2)
        async with asyncio.timeout(4):
            with pytest.raises(McpError, match="disk is on fire"):
                await server.call_tool("crash", {}, {})
        assert all(map(_is_gone, map(int, pids.read_text().split())))


async def test_no_program_stays_when_the_app_is_killed(tmp_path: Path) -> None:
    """The desktop app ends its server program like this every time, so nothing can be tidied up."""
    pids = tmp_path / "pids"
    app = subprocess.Popen(
        [sys.executable, "-c", _APP, mcp_client.__file__, mcp_server.__file__],
        stdout=subprocess.PIPE,
        env={**os.environ, "MCP_PIDS": str(pids), "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert app.stdout is not None
    assert app.stdout.readline() == b"ready\n"
    await _until(lambda: len(pids.read_text().split()) == 3)
    programs = [int(p) for p in pids.read_text().split()]
    keepers = [int(Path(f"/proc/{p}/stat").read_text().rsplit(")", 1)[1].split()[1]) for p in programs]
    assert not any(map(_is_gone, [*programs, *keepers]))
    app.send_signal(signal.SIGKILL)
    app.wait()
    await _until(lambda: all(map(_is_gone, [*programs, *keepers])), within_s=8)


# Opens a normal server and a stubborn one with a child. Loads only the client, to start quickly
_APP = """
import asyncio, importlib.util, os, sys
from collections import deque

spec = importlib.util.spec_from_file_location("client", sys.argv[1])
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)

async def main():
    links = [client.ProgramLink([sys.executable, sys.argv[2], *w], dict(os.environ), deque()) for w in ([], ["stubborn"])]
    for link in links:
        await client.McpConnection(link).open()
    print("ready", flush=True)
    await asyncio.sleep(60)

asyncio.run(main())
"""
