"""The gate of the app's browser: who gets through, what it refuses, and that what gets through works as without it.

Bare sockets take the place of the browser. What a real one does shows `fakes/gate_pages.py`, on GitHub.
"""

from __future__ import annotations

import asyncio
import base64
import os
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import pytest

from harnass import addresses
from harnass.addresses import is_blocked_ip, is_this_computer, plain_host
from harnass.runtime import browser_gate
from harnass.runtime.browser_gate import (
    CHROMIUM_FLAGS,
    GATE_HEADER,
    LEADS_INSIDE,
    ONLY_THESE,
    Gate,
    Refused,
    auth_answer,
    context_options,
    fetch_options,
    file_allowed,
    only_ports,
)
from tests.fakes import gate_pages
from tests.fakes.gate_pages import Site, Trap, masked_frame, read_frame

_PUBLIC = "93.184.216.34"
Answer = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def _proof(gate: Gate) -> str:
    name, secret = gate.credentials
    return f"Proxy-Authorization: Basic {base64.b64encode(f'{name}:{secret}'.encode()).decode()}\r\n" if secret else ""


def _request(gate: Gate, first: str, *headers: str, body: bytes = b"") -> bytes:
    """A request with the gate's secret. Without a `Host` of its own, one that fits the address is not needed here."""
    return f"{first} HTTP/1.1\r\n{_proof(gate)}{''.join(f'{line}\r\n' for line in headers)}\r\n".encode() + body


async def _open(gate: Gate, *first: bytes) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", gate.port)
    for piece in first:
        writer.write(piece)
    return reader, writer


async def _answer(reader: asyncio.StreamReader, *, empty: bool = False) -> tuple[int, dict[str, str], bytes]:
    """Read one answer, strictly."""
    async with asyncio.timeout(5):
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")[:-2]
        headers = {name.lower(): value for name, _, value in (line.partition(": ") for line in head[1:])}
        status, body = int(head[0].split(" ")[1]), b""
        if empty or status in (100, 103, 204, 304) or (status == 200 and " Connected" in head[0]):
            pass
        elif "transfer-encoding" in headers:
            assert headers["transfer-encoding"] == "chunked" and "content-length" not in headers
            while size := int(await reader.readuntil(b"\r\n"), 16):
                body += await reader.readexactly(size)
                assert await reader.readexactly(2) == b"\r\n"
            assert await reader.readexactly(2) == b"\r\n"
        else:
            body = await reader.readexactly(int(headers["content-length"]))
    return status, headers, body


async def _ask(gate: Gate, first: str, *headers: str, body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
    """One request on a connection of its own."""
    reader, writer = await _open(gate, _request(gate, first, *headers, body=body))
    try:
        return await _answer(reader, empty=first.startswith("HEAD"))
    finally:
        writer.close()


@asynccontextmanager
async def _server(answer: Answer) -> AsyncIterator[int]:
    """A server that does what the test says, once for each connection."""

    async def take(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError, EOFError):
            await answer(reader, writer)
        writer.close()

    server = await asyncio.start_server(take, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


def _says(answer: bytes, heads: list[str] | None = None) -> Answer:
    async def take(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        if heads is not None:
            heads.append(head)
        writer.write(answer)

    return take


def _anywhere(_host: str, _port: int) -> bool:
    return True


def _names(monkeypatch: pytest.MonkeyPatch, *found: list[str] | OSError) -> list[str]:
    """Stand in for looking up names. Each lookup takes the next answer, the last one stays."""
    answers, asked = list(found), []

    def look_up(host: str, port: object, *_args: object, **_more: object) -> list[tuple]:
        asked.append(host)
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, OSError):
            raise answer
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port or 0)) for a in answer]

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    return asked


def _connects(monkeypatch: pytest.MonkeyPatch, port: int) -> list[str]:
    """Let every address of the internet lead to one server of the test. Notes where the gate wanted to go."""
    went: list[str] = []
    real = browser_gate._connect

    async def connect(address: str, _port: int) -> object:
        went.append(address)
        return await real("127.0.0.1", port)

    monkeypatch.setattr(browser_gate, "_connect", connect)
    return went


# ---------------------------------------------------------------------------------------- the seven tries


async def test_an_outside_site_is_refused_and_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _names(monkeypatch, [_PUBLIC])
    async with Gate(only_ports(lambda: {80, 443})) as gate:
        status, headers, body = await _ask(gate, "GET http://outside.test/a.js?key=abc")
        assert status == 403 and headers[GATE_HEADER.lower()] == "refused" and headers["content-type"].startswith("text/plain")
        assert headers["access-control-allow-origin"] == "*", "or the console would speak of CORS"
        assert body.decode() == f"harnassLLM keeps this page from outside.test: {ONLY_THESE}.\n"
        assert (await _ask(gate, "CONNECT outside.test:443"))[0] == 403
        assert {(r.host, r.port, r.kind) for r in gate.refused} == gate_pages.wanted("/outside", 0)
    assert asked == [], "a name that is not allowed is not even looked up"


async def test_a_forbidden_local_port_is_refused_and_listed() -> None:
    async with Site() as site, Trap() as trap, Gate(only_ports(lambda: {site.port})) as gate:
        for host in ("127.0.0.1", "localhost", "[::1]", "app.localhost"):
            for method in ("GET", "POST", "OPTIONS", "HEAD"):
                reader, writer = await _open(gate, _request(gate, f"{method} http://{host}:{trap.port}/"))
                assert (await _answer(reader, empty=method == "HEAD"))[0] == 403
                assert await asyncio.wait_for(reader.read(), 5) == b"", "nothing follows, a HEAD gets no text"
                writer.close()
        assert (await _ask(gate, f"GET {site.address}/"))[2] == b"the site"
        assert trap.came == [] and {(r.port, r.times) for r in gate.refused} == {(trap.port, 4)}


async def test_a_redirect_to_a_forbidden_port_is_refused() -> None:
    async with Trap() as trap, Site(trap.port) as site, Gate(only_ports(lambda: {site.port})) as gate:
        status, headers, _ = await _ask(gate, f"GET {site.address}/away")
        assert status == 302, "the browser follows it, and comes here again"
        assert (await _ask(gate, f"GET {headers['location']}"))[0] == 403
        assert trap.came == [] and {(r.host, r.port, r.kind) for r in gate.refused} == gate_pages.wanted("/redirect", trap.port)


async def test_a_websocket_opens_only_to_an_allowed_port() -> None:
    async with Trap() as trap, Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        assert (await _ask(gate, f"CONNECT 127.0.0.1:{trap.port}"))[0] == 403
        assert (await _ask(gate, "CONNECT outside.test:80"))[0] == 403
        assert trap.came == [] and {(r.host, r.port, r.kind) for r in gate.refused} == gate_pages.wanted("/socket", trap.port)
        reader, writer = await _socket(gate, site)
        writer.write(masked_frame("are you there?"))
        assert await asyncio.wait_for(read_frame(reader), 5) == "are you there?"
        writer.close()


async def _socket(gate: Gate, site: Site) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a WebSocket as Chromium does it through a proxy: a tunnel, and the usual handshake inside."""
    reader, writer = await _open(gate, _request(gate, f"CONNECT 127.0.0.1:{site.port}"))
    assert (await _answer(reader))[0] == 200
    writer.write(b"GET /live HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: AAAA\r\n\r\n")
    assert b" 101 " in await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
    assert await asyncio.wait_for(read_frame(reader), 5) == "hello"
    return reader, writer


async def test_a_worker_has_no_other_way() -> None:
    """To the gate a worker is one more connection. Nothing that one connection was allowed counts for another one."""
    async with Trap() as trap, Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        page, page_out = await _open(gate, _request(gate, f"GET {site.address}/"))
        assert (await _answer(page))[0] == 200
        worker, worker_out = await _open(gate, _request(gate, f"GET http://127.0.0.1:{trap.port}/"))
        assert (await _answer(worker))[0] == 403
        assert (await _ask(gate, f"CONNECT 127.0.0.1:{trap.port}"))[0] == 403
        assert trap.came == [] and {(r.host, r.port, r.kind) for r in gate.refused} == gate_pages.wanted("/worker", trap.port)
        page_out.close()
        worker_out.close()


async def test_a_bare_address_is_refused_in_every_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    _names(monkeypatch, [_PUBLIC])
    async with Trap() as trap, Gate(only_ports(lambda: {80})) as gate:
        for host in ("192.0.2.1:80", "169.254.169.254:80", "[fe80::1]:80", "0.0.0.0:80", "127.0.0.2:80", "[::]:80", "2130706434:80"):
            assert (await _ask(gate, f"GET http://{host}/"))[0] == 403, host
            assert (await _ask(gate, f"CONNECT {host}"))[0] == 403, host
        for host in ("2130706433", "0x7f.1", "0177.0.0.1", "127.1", "[::ffff:127.0.0.1]", "[0:0:0:0:0:0:0:1]", "LOCALHOST.", "%31"):
            assert (await _ask(gate, f"GET http://{host}:{trap.port}/"))[0] in (400, 403), host
            assert (await _ask(gate, f"CONNECT {host}:{trap.port}"))[0] in (400, 403), host
        assert trap.came == []


def test_a_file_outside_of_the_project_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "my shop"
    (root / "js").mkdir(parents=True)
    (root / ".git").mkdir()
    for name in ("index.html", "js/a b.js", ".env", ".git/config", "server.key", "50% off.html"):
        (root / name).write_text("x")
    (tmp_path / "secret.txt").write_text("x")
    (tmp_path / "my shop 2").mkdir()
    (tmp_path / "my shop 2" / "x.js").write_text("x")
    page = (root / "index.html").as_uri()
    base = root.as_uri()
    for fine in (page, f"{page}?a=../..#b", (root / "js" / "a b.js").as_uri(), f"{base}/js/../index.html", f"{base}/gone.js", f"{base}/50%25%20off.html"):
        assert file_allowed(fine, root), fine
    outside = [
        (tmp_path / "secret.txt").as_uri(), f"{base}/../secret.txt", f"{base}/%2e%2e/secret.txt", f"{base}/js/..%2f..%2f..%2fsecret.txt",
        f"{base}%202/x.js", base, f"{base}/js", f"{base}/.env", f"{base}/.git/config", f"{base}/server.key", f"{base}/index.html%00.js",
        "file:///etc/hostname", "file:///", "file:", "file:index.html", "http://127.0.0.1/index.html", page.replace("file:///", "file://server/"),
        page.replace("file:///", "file:////"), page.replace("file:///", "file:///\\"), f"{base}/js\\..\\..\\..\\secret.txt", "file://[::1/x",
    ]  # fmt: skip
    for bad in outside:
        assert not file_allowed(bad, root), bad


@pytest.mark.skipif(sys.platform == "win32", reason="links need a right of their own there")
def test_a_link_does_not_lead_out_of_the_project(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    root.mkdir()
    (root / ".env").write_text("x")
    (root / "real.js").write_text("x")
    (tmp_path / "secret.txt").write_text("x")
    (root / "out.js").symlink_to(tmp_path / "secret.txt")
    (root / "up").symlink_to(tmp_path)
    (root / "env.txt").symlink_to(root / ".env")
    (root / "inner.js").symlink_to("real.js")
    (tmp_path / "door").symlink_to(root)
    os.mkfifo(root / "pipe")
    for bad in ("out.js", "up/secret.txt", "env.txt", "pipe"):
        assert not file_allowed(f"{root.as_uri()}/{bad}", root), bad
    assert file_allowed(f"{root.as_uri()}/inner.js", root) and file_allowed(f"{root.as_uri()}/up/shop/real.js", root)
    assert file_allowed(f"{root.as_uri()}/real.js", tmp_path / "door") and file_allowed(f"{(tmp_path / 'door').as_uri()}/real.js", root)


async def test_a_file_address_is_nothing_for_the_gate() -> None:
    async with Gate(_anywhere) as gate:
        assert (await _ask(gate, "GET file:///etc/hostname"))[0] == 400


# ---------------------------------------------------------------------------------------- who decides


async def test_the_apps_own_servers_are_closed_to_a_page() -> None:
    """The backend with its password, the model server and other gates. Nobody has to name them, they are not on the list."""
    async with Trap() as backend, Trap() as model, Site() as site:
        async with Gate(only_ports(lambda: {site.port})) as other, Gate(only_ports(lambda: {site.port})) as gate:
            for port in (backend.port, model.port, other.port, gate.port):
                for first in (f"GET http://127.0.0.1:{port}/api/settings", f"CONNECT localhost:{port}"):
                    assert (await _ask(gate, first))[0] == 403
            assert backend.came == model.came == []
            assert [r.port for r in gate.refused] == [p for p in (backend.port, model.port, other.port, gate.port) for _ in range(2)]


async def test_a_gate_leads_to_no_gate_even_if_everything_is_allowed() -> None:
    async with Gate(_anywhere) as other, Gate(_anywhere) as gate:
        for port in (other.port, gate.port):
            assert (await _ask(gate, f"CONNECT 127.0.0.1:{port}"))[0] == 403
            assert (await _ask(gate, f"GET http://127.0.0.1:{port}/"))[0] == 403


async def test_a_port_that_comes_and_goes_counts_from_the_next_request() -> None:
    ports: set[int] = set()
    async with Site() as site, Gate(only_ports(lambda: ports)) as gate:
        reader, writer = await _open(gate)
        for open_now, status in ((True, 200), (False, 403)):
            ports |= {site.port}
            if not open_now:
                ports.clear()
            writer.write(_request(gate, f"GET {site.address}/"))
            assert (await _answer(reader))[0] == status, "on the same connection too"
        writer.close()


async def test_allowed_hears_one_spelling() -> None:
    heard: list[tuple[str, int]] = []

    def allowed(host: str, port: int) -> bool:
        heard.append((host, port))
        return False

    async with Gate(allowed) as gate:
        for target in ("http://LOCALHOST.:81/", "http://127.0.0.1/", "http://[::1]:81/", "http://a.localhost:81/", "HTTP://CDN.Example.TEST./"):
            await _ask(gate, f"GET {target}")
    assert heard == [("localhost", 81), ("localhost", 80), ("localhost", 81), ("localhost", 81), ("cdn.example.test", 80)]


@pytest.mark.parametrize("wrong", [RuntimeError("no list"), "yes", 1, None])
async def test_a_check_that_fails_is_a_no(wrong: object) -> None:
    def allowed(_host: str, _port: int) -> bool:
        if isinstance(wrong, Exception):
            raise wrong
        return wrong  # type: ignore[return-value]

    async with Trap() as trap, Gate(allowed) as gate:
        assert (await _ask(gate, f"GET http://127.0.0.1:{trap.port}/"))[0] == 403 and trap.came == []


async def test_an_allowed_site_is_reached_at_the_address_that_was_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _names(monkeypatch, [_PUBLIC], ["127.0.0.1"])
    heads: list[str] = []
    async with _server(_says(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", heads)) as port:
        went = _connects(monkeypatch, port)
        async with Gate(lambda host, port: (host, port) == ("cdn.example.test", 8080)) as gate:
            assert (await _ask(gate, "GET http://cdn.example.test:8080/a.js"))[2] == b"ok"
            assert went == [_PUBLIC] and asked == ["cdn.example.test"], "looked up once, and then only the address counts"
            assert "Host: cdn.example.test:8080\r\n" in heads[0]
            # The next time the name leads somewhere else, as a page can arrange it with a name of its own
            assert (await _ask(gate, "GET http://cdn.example.test:8080/a.js"))[0] == 403
            assert (await _ask(gate, "CONNECT cdn.example.test:8080"))[0] == 403
            assert went == [_PUBLIC] and {r.why for r in gate.refused} == {LEADS_INSIDE}


@pytest.mark.parametrize(
    "own", ["127.0.0.1", "192.168.1.1", "169.254.169.254", "100.101.102.103", "::1", "fd00::1", "fec0::1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "::"]
)
async def test_an_allowed_name_may_not_lead_inside(monkeypatch: pytest.MonkeyPatch, own: str) -> None:
    _names(monkeypatch, [_PUBLIC, own])
    went = _connects(monkeypatch, 1)
    async with Gate(_anywhere) as gate:
        assert (await _ask(gate, "GET http://cdn.example.test/"))[0] == 403
        bare = f"[{own}]" if ":" in own else own
        if not is_this_computer(own):
            assert (await _ask(gate, f"CONNECT {bare}:443"))[0] == 403
    assert went == [] and is_blocked_ip(own)


async def test_an_allowed_name_may_not_lead_to_this_computer_by_its_public_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """At home each device has a public address of IPv6, and programs listen on it. No list of private addresses knows it."""
    assert addresses._same_network("2a02:8071::5", "2a02:8071::5") and addresses._same_network("2a02:8071::99", "2a02:8071::5")
    assert not addresses._same_network("2a02:8071:0:1::5", "2a02:8071::5") and not addresses._same_network(_PUBLIC, "192.168.1.5")
    assert addresses._same_network(_PUBLIC, _PUBLIC), "a rented computer with a public address of its own"
    assert addresses.is_own_network("127.0.0.1") and not addresses.is_own_network("192.0.2.1")
    _names(monkeypatch, [_PUBLIC])
    went = _connects(monkeypatch, 1)
    monkeypatch.setattr(browser_gate, "is_own_network", lambda address: address == _PUBLIC)
    async with Gate(_anywhere) as gate:
        assert (await _ask(gate, "CONNECT cdn.example.test:443"))[0] == 403
        assert went == [] and gate.refused[0].why == LEADS_INSIDE


async def test_which_addresses_are_tried_for_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    went: list[str] = []

    async def connect(address: str, _port: int) -> object:
        went.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr(browser_gate, "_connect", connect)
    asked = _names(monkeypatch, [_PUBLIC])
    async with Gate(only_ports(lambda: {5173})) as gate:
        for host, tried in (("localhost", ["127.0.0.1", "::1"]), ("a.localhost", ["127.0.0.1", "::1"]), ("127.0.0.1", ["127.0.0.1"]), ("[::1]", ["::1"])):
            went.clear()
            assert (await _ask(gate, f"GET http://{host}:5173/"))[0] == 502 and went == tried
    assert asked == [], "nobody can give these names another address"


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux connects a socket to itself")
async def test_a_socket_that_found_itself_is_no_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page that asks again and again for a dev server that has ended would at some time talk to the gate's own socket."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    loop = asyncio.get_running_loop()
    real = loop.create_connection
    monkeypatch.setattr(loop, "create_connection", lambda make, host, to, **more: real(make, host, to, local_addr=(host, to), **more))
    async with Gate(only_ports(lambda: {port})) as gate:
        raw = socket.create_connection(("127.0.0.1", gate.port))
        raw.setblocking(False)
        await loop.sock_sendall(raw, _request(gate, f"CONNECT 127.0.0.1:{port}"))
        assert (await asyncio.wait_for(loop.sock_recv(raw, 100), 5)).startswith(b"HTTP/1.1 502 ")
        raw.close()


async def test_the_next_address_is_tried_and_an_unknown_name_gets_a_clear_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _names(monkeypatch, ["2606:4700::1", _PUBLIC], socket.gaierror("not known"))
    went: list[str] = []

    async def connect(address: str, _port: int) -> object:
        went.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr(browser_gate, "_connect", connect)
    async with Gate(_anywhere) as gate:
        status, headers, body = await _ask(gate, "GET http://cdn.example.test/")
        assert status == 502 and went == ["2606:4700::1", _PUBLIC] and headers[GATE_HEADER.lower()] == "no answer"
        assert body == b"Nothing answers at cdn.example.test.\n"
        assert (await _ask(gate, "GET http://nobody.test/"))[0] == 502 and gate.refused == []


async def test_a_dev_server_that_has_ended() -> None:
    async with Site() as site:
        gone = site.port
    async with Gate(only_ports(lambda: {gone})) as gate:
        status, headers, body = await _ask(gate, f"GET http://127.0.0.1:{gone}/")
        assert (status, headers[GATE_HEADER.lower()], body) == (502, "no answer", f"Nothing answers at 127.0.0.1:{gone}.\n".encode())
        assert (await _ask(gate, f"CONNECT localhost:{gone}"))[0] == 502 and gate.refused == []


async def test_localhost_finds_a_server_that_listens_only_on_the_newer_address() -> None:
    try:
        server = await asyncio.start_server(_says(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"), "::1", 0)
    except OSError:
        pytest.skip("this computer has no IPv6")
    port = server.sockets[0].getsockname()[1]
    async with Gate(only_ports(lambda: {port})) as gate:
        assert (await _ask(gate, f"GET http://localhost:{port}/"))[2] == b"ok"
        assert (await _ask(gate, f"GET http://[::1]:{port}/"))[2] == b"ok"
        assert (await _ask(gate, f"GET http://127.0.0.1:{port}/"))[0] == 502, "whoever names an address gets that one"
    server.close()


# ---------------------------------------------------------------------------------------- the secret


async def test_without_the_secret_the_gate_is_of_no_use() -> None:
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate, Gate(only_ports(lambda: {site.port})) as other:
        wrong = ["", _proof(other), "Proxy-Authorization: Basic aGFybmFzczo=\r\n", f"Authorization:{_proof(gate).partition(':')[2]}", _proof(gate) * 2, "Proxy-Authorization: \xff\r\n"]
        for proof in wrong:
            for first in (f"GET {site.address}/", f"CONNECT 127.0.0.1:{site.port}", f"GET {gate.ready_url}"):
                reader, writer = await _open(gate, f"{first} HTTP/1.1\r\n{proof}\r\n".encode("latin-1"))
                status, headers, _ = await _answer(reader)
                assert status == 407 and headers["proxy-authenticate"] == 'Basic realm="harnassLLM"'
                writer.close()
        assert not gate.known.is_set() and site.asked == [] and gate.refused == []
        assert (await _ask(gate, f"GET {gate.ready_url}"))[2] == b"ready\n" and gate.known.is_set()
        assert gate.credentials != other.credentials and len(gate.credentials[1]) >= 32


async def test_a_website_in_another_browser_learns_nothing() -> None:
    """It can ask this computer's ports one by one. The gate's answer does not let it read anything."""
    async with Gate(_anywhere) as gate:
        for first in ("GET / HTTP/1.1\r\nHost: 127.0.0.1", f"GET {gate.ready_url} HTTP/1.1"):
            reader, writer = await _open(gate, f"{first}\r\nOrigin: https://shop.test\r\n\r\n".encode())
            status, headers, _ = await _answer(reader)
            assert status in (400, 407) and "access-control-allow-origin" not in headers
            writer.close()


async def test_the_secret_is_never_passed_on() -> None:
    heads: list[str] = []
    async with _server(_says(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", heads)) as port, Gate(only_ports(lambda: {port})) as gate:
        await _ask(gate, f"GET http://localhost:{port}/a?b=1", "Proxy-Connection: keep-alive", "X-Mine: 1", "Connection: X-Mine, close", "TE: trailers", "Cookie: a=b")
        assert heads == [f"GET /a?b=1 HTTP/1.1\r\nHost: localhost:{port}\r\nCookie: a=b\r\nConnection: close\r\n\r\n"]
        assert gate.credentials[1] not in repr(gate) + str(context_options(gate)) + str(fetch_options())


async def test_a_gate_without_a_secret() -> None:
    async with Site() as site, Gate(only_ports(lambda: {site.port}), secret=False) as gate:
        assert gate.known.is_set() and gate.credentials[1] == ""
        assert (await _ask(gate, f"GET {site.address}/"))[0] == 200


async def test_only_the_gate_itself_gets_the_secret_from_the_browser() -> None:
    async with Gate(_anywhere) as gate:
        name, secret = gate.credentials
        asks = {"source": "Proxy", "origin": f"http://{gate.address}", "scheme": "basic", "realm": "harnassLLM"}
        assert auth_answer(gate, {"authChallenge": asks}) == {"response": "ProvideCredentials", "username": name, "password": secret}
        for wrong in ({**asks, "source": "Server"}, {**asks, "origin": "http://127.0.0.1:1"}, {}):
            assert auth_answer(gate, {"authChallenge": wrong}) == {"response": "CancelAuth"}


async def test_a_server_cannot_ask_for_the_secret() -> None:
    """Its 407 would look to the browser like one of the gate."""
    asks = b"HTTP/1.1 407 Give\r\nProxy-Authenticate: Basic realm=x\r\nX-Harnass-Gate: refused\r\nContent-Length: 0\r\n\r\n"
    async with _server(_says(asks)) as port, Gate(only_ports(lambda: {port})) as gate:
        status, headers, _ = await _ask(gate, f"GET http://127.0.0.1:{port}/")
        assert status == 502 and not {"proxy-authenticate", GATE_HEADER.lower()} & headers.keys()


# ---------------------------------------------------------------------------------------- HTTP as it has to be


async def test_one_connection_carries_many_requests_and_each_is_checked() -> None:
    async with Trap() as trap, Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        fine, bad = _request(gate, f"GET {site.address}/"), _request(gate, f"GET http://127.0.0.1:{trap.port}/")
        reader, writer = await _open(gate)
        for _ in range(3):
            writer.write(fine)
            status, headers, body = await _answer(reader)
            assert (status, headers["connection"], body) == (200, "keep-alive", b"the site")
        writer.write(fine + bad + fine)  # in one packet
        assert [(await _answer(reader))[0] for _ in range(2)] == [200, 403]
        assert await asyncio.wait_for(reader.read(), 5) == b"", "what follows a refused request is not read"
        assert trap.came == [] and len(site.asked) == 4
        writer.close()


async def test_answers_without_a_body() -> None:
    for status in ("204 No Content", "304 Not Modified"):
        answer = f"HTTP/1.1 {status}\r\nETag: x\r\nContent-Length: 5\r\n\r\n".encode()
        async with _server(_says(answer)) as port, Gate(only_ports(lambda p=port: {p})) as gate:
            reader, writer = await _open(gate, _request(gate, f"GET http://127.0.0.1:{port}/") * 2)
            for _ in range(2):
                got, headers, _ = await _answer(reader)
                assert got == int(status[:3]) and headers["etag"] == "x" and "transfer-encoding" not in headers
            writer.close()
    async with _server(_says(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n")) as port, Gate(only_ports(lambda: {port})) as gate:
        reader, writer = await _open(gate, _request(gate, f"HEAD http://127.0.0.1:{port}/") * 2)
        for _ in range(2):
            assert (await _answer(reader, empty=True))[1]["content-length"] == "5"
        writer.close()


@pytest.mark.parametrize(
    "answer",
    [
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n3;x=y\r\ndef\r\n0\r\nTrailer: 1\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nabcdef and more than it said",
        b"HTTP/1.1 200 OK\r\nContent-Length: 6, 6\r\n\r\nabcdef",
        b"HTTP/1.0 200 OK\r\n\r\nabcdef",  # its end shows only when the server closes
        b"HTTP/1.1 200\nContent-Length: 6\n\nabcdef",  # a server that somebody wrote in an evening
        b"HTTP/1.1 103 Early Hints\r\nLink: </a.css>\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nabcdef",
        b"HTTP/1.1 200 OK\r\nX-Old: a\r\n  b\r\nContent-Length : 6\r\n: nothing\r\n\r\nabcdef",
    ],
)
async def test_every_way_to_end_an_answer(answer: bytes) -> None:
    async with _server(_says(answer)) as port, Gate(only_ports(lambda: {port})) as gate:
        reader, writer = await _open(gate, _request(gate, f"GET http://127.0.0.1:{port}/") * 2)
        for _ in range(2):  # the second one comes right only if the first one ended where it should
            got = await _answer(reader)
            if got[0] == 103:
                got = await _answer(reader)
            assert (got[0], got[2]) == (200, b"abcdef")
        writer.close()


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        b"hello\r\n\r\n",
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: x\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\nabcdef",
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip\r\n\r\nabc",
        b"HTTP/1.1 200 OK\r\nContent-Length: -1\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70_000 + b"\r\n\r\n",
    ],
)
async def test_an_answer_that_cannot_be_read_is_said_plainly(answer: bytes) -> None:
    async with _server(_says(answer)) as port, Gate(only_ports(lambda: {port})) as gate:
        status, headers, body = await _ask(gate, f"GET http://127.0.0.1:{port}/")
        assert status == 502 and headers[GATE_HEADER.lower()] == "no answer" and f"127.0.0.1:{port} ".encode() in body


@pytest.mark.parametrize(
    "answer", [b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nabc", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n"]
)
async def test_an_answer_that_breaks_off_does_not_look_whole(answer: bytes) -> None:
    async with _server(_says(answer)) as port, Gate(only_ports(lambda: {port})) as gate:
        reader, writer = await _open(gate, _request(gate, f"GET http://127.0.0.1:{port}/"))
        with pytest.raises((asyncio.IncompleteReadError, ConnectionError)):
            await _answer(reader)
        writer.close()


async def test_a_body_goes_out_as_it_came() -> None:
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        assert (await _ask(gate, f"POST {site.address}/", "Content-Length: 3", body=b"abc"))[2] == b"abc"
        assert (await _ask(gate, f"POST {site.address}/"))[2] == b"the site"
        assert "content-length: 0" in site.asked[-1].lower()
    bodies: list[bytes] = []

    async def chunks(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        assert b"Transfer-Encoding: chunked\r\n" in head and b"Content-Length" not in head
        bodies.append(await reader.readuntil(b"0\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

    async with _server(chunks) as port, Gate(only_ports(lambda: {port})) as gate:
        ask = _request(gate, f"POST http://127.0.0.1:{port}/", "Transfer-Encoding: Chunked", body=b"3\r\nabc\r\n2;a=b\r\nde\r\n0\r\nX: y\r\n\r\n")
        reader, writer = await _open(gate, ask * 2)
        assert [(await _answer(reader))[2] for _ in range(2)] == [b"ok", b"ok"]
        assert bodies == [b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"] * 2
        writer.close()


async def test_a_client_may_wait_for_the_go_ahead() -> None:
    async def careful(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert b"Expect: 100-continue" in await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\n" + await reader.readexactly(3))

    async with _server(careful) as port, Gate(only_ports(lambda: {port})) as gate:
        reader, writer = await _open(gate, _request(gate, f"POST http://127.0.0.1:{port}/", "Content-Length: 3", "Expect: 100-continue"))
        assert (await _answer(reader))[0] == 100
        writer.write(b"abc")
        assert (await _answer(reader))[2] == b"abc"
        writer.close()


async def test_an_answer_before_the_whole_question_ends_the_connection() -> None:
    """The rest of the body would be taken for a request of its own."""
    async with Trap() as trap, _server(_says(b"HTTP/1.1 413 Too Large\r\nContent-Length: 0\r\n\r\n")) as port, Gate(only_ports(lambda: {port})) as gate:
        hidden = _request(gate, f"GET http://127.0.0.1:{trap.port}/")
        reader, writer = await _open(gate, _request(gate, f"POST http://127.0.0.1:{port}/", "Content-Length: 900000", body=b"x"))
        assert (await _answer(reader))[0] == 413
        writer.write(hidden)
        assert await asyncio.wait_for(reader.read(), 5) == b"" and trap.came == [] and gate.refused == []
        writer.close()


_ODD = [
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nContent-Length: 3\r\nTransfer-Encoding: chunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nContent-Length: 3\r\nContent-Length: 3\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nContent-Length: +3\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nContent-Length: 3, 3\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nContent-Length: \u00b2\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nTransfer-Encoding: gzip, chunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nTransfer-Encoding: xchunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nTransfer-Encoding : chunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nX: 1\r\n Transfer-Encoding: chunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\n\tX: 1\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nno colon\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\n: empty\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nX: a\rTransfer-Encoding: chunked\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nX: a\nY: b\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nX: a\0b\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\r\nHost: a\r\nHost: b\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1\n",
    "\r\nGET http://127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.0\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/2.0\r\n",
    "GET http://127.0.0.1:PORT/\r\n",
    "GET  http://127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:PORT/ HTTP/1.1 \r\n",
    "GET http://127.0.0.1:PORT/a b HTTP/1.1\r\n",
    "G(T http://127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET http://u:p@127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:PORT\\@outside.test/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:PORT#@outside.test/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:PORT/#x HTTP/1.1\r\n",
    "GET http:127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET http:///127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET https://127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET ws://127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET //127.0.0.1:PORT/ HTTP/1.1\r\n",
    "GET /index.html HTTP/1.1\r\nHost: 127.0.0.1:PORT\r\n",
    "OPTIONS * HTTP/1.1\r\nHost: 127.0.0.1:PORT\r\n",
    "GET http://127.0.0.1:0/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:65616/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:+80/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:/ HTTP/1.1\r\n",
    "GET http://127.0.0.1:PORT:80/ HTTP/1.1\r\n",
    "GET http://::1:PORT/ HTTP/1.1\r\n",
    "GET http://[::1%25lo]:PORT/ HTTP/1.1\r\n",
    "GET http://[::1]x:PORT/ HTTP/1.1\r\n",
    "CONNECT 127.0.0.1 HTTP/1.1\r\n",
    "CONNECT http://127.0.0.1:PORT HTTP/1.1\r\n",
    "CONNECT 127.0.0.1:PORT/ HTTP/1.1\r\n",
    "CONNECT 127.0.0.1:PORT HTTP/1.1\r\nContent-Length: 5\r\n",
]


@pytest.mark.parametrize("head", _ODD)
async def test_what_can_be_read_in_two_ways_is_refused(head: str) -> None:
    """Otherwise the gate could check one request, and the server read another one out of it."""
    async with Trap() as trap, Gate(_anywhere) as gate:
        text = head.replace("PORT", str(trap.port))
        reader, writer = await _open(gate, f"{text}{_proof(gate)}\r\n".encode("latin-1"))
        assert (await _answer(reader))[0] == 400
        assert await asyncio.wait_for(reader.read(), 5) == b"" and trap.came == []
        writer.close()


@pytest.mark.parametrize("body", [b"zz\r\nabc", b"3\r\nabcd\r\n0\r\n\r\n", b"3\nabc\r\n0\r\n\r\n", b"-1\r\n", b"ffffffffffffffffffff\r\n", b"3 x\r\nabc\r\n0\r\n\r\n"])
async def test_a_body_that_cannot_be_read_ends_the_request(body: bytes) -> None:
    async def patient(reader: asyncio.StreamReader, _writer: asyncio.StreamWriter) -> None:
        await reader.read()

    async with _server(patient) as port, Gate(only_ports(lambda: {port})) as gate:
        assert (await _ask(gate, f"POST http://127.0.0.1:{port}/", "Transfer-Encoding: chunked", body=body))[0] == 400


async def test_a_host_that_lies_is_put_right() -> None:
    heads: list[str] = []
    async with _server(_says(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n", heads)) as port, Gate(only_ports(lambda: {port})) as gate:
        await _ask(gate, f"GET http://LOCALHOST.:{port}?x", "Host: 127.0.0.1:9999", "X-Forwarded-Host: a")
        assert heads[0].startswith(f"GET /?x HTTP/1.1\r\nHost: localhost:{port}\r\n") and "9999" not in heads[0]
        # Nor can a request turn its connection into one of another kind, where the gate would no longer read along
        for named in ("Upgrade, HTTP2-Settings", "keep-alive"):
            await _ask(gate, f"GET http://localhost:{port}/", f"Connection: {named}", "Upgrade: h2c", "HTTP2-Settings: AAA")
            assert heads[-1] == f"GET / HTTP/1.1\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n"


# ---------------------------------------------------------------------------------------- tunnels, streams, limits


async def test_a_tunnel_leads_to_one_place_only() -> None:
    """What looks like a request for another place inside of a tunnel goes to the allowed server, as plain letters."""
    heads: list[str] = []
    async with Trap() as trap, _server(_says(b"bye", heads)) as port, Gate(only_ports(lambda: {port})) as gate:
        inside = f"GET http://127.0.0.1:{trap.port}/ HTTP/1.1\r\n\r\n".encode()
        reader, writer = await _open(gate, _request(gate, f"CONNECT 127.0.0.1:{port}") + inside)  # in one packet
        assert (await _answer(reader))[0] == 200
        assert await asyncio.wait_for(reader.read(), 5) == b"bye"
        assert heads == [inside.decode()] and trap.came == []
        writer.close()


async def test_hot_reload_works_through_the_gate() -> None:
    """A WebSocket that stays open, and server-sent events, each as soon as the server says it."""
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        reader, writer = await _socket(gate, site)
        events, events_out = await _open(gate, _request(gate, f"GET {site.address}/events"))
        head = await asyncio.wait_for(events.readuntil(b"\r\n\r\n"), 5)
        assert b"text/event-stream" in head
        assert await asyncio.wait_for(events.readuntil(b"first\n\n\r\n"), 5)
        assert await asyncio.wait_for(events.readuntil(b"second\n\n\r\n"), 5)
        for text in ("full-reload", "x" * 3000):
            site.push(text)
            assert await asyncio.wait_for(read_frame(reader), 5) == text
        writer.close()
        events_out.close()


async def test_fifty_connections_at_once() -> None:
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        sockets = await asyncio.gather(*(_socket(gate, site) for _ in range(25)))
        got = await asyncio.gather(*(_ask(gate, f"POST {site.address}/", "Content-Length: 2", body=b"%02d" % n) for n in range(25)))
        assert [body for _, _, body in got] == [b"%02d" % n for n in range(25)]
        for n, (_, writer) in enumerate(sockets):
            writer.write(masked_frame(f"{n}"))
        assert await asyncio.gather(*(asyncio.wait_for(read_frame(reader), 5) for reader, _ in sockets)) == [str(n) for n in range(25)]
        for _, writer in sockets:
            writer.close()


async def _never_ending(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, sent: list[int]) -> None:
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000000000\r\n\r\n")
    while True:
        writer.write(b"x" * 65_536)
        await writer.drain()
        sent[0] += 65_536


async def test_a_slow_reader_holds_the_server_up_instead_of_filling_the_memory() -> None:
    sent = [0]
    async with _server(lambda r, w: _never_ending(r, w, sent)) as port, Gate(only_ports(lambda: {port})) as gate:
        reader, writer = await asyncio.open_connection("127.0.0.1", gate.port, limit=1024)
        writer.write(_request(gate, f"GET http://127.0.0.1:{port}/big"))
        before = -1
        while before != sent[0]:  # until nothing moves any more
            before = sent[0]
            await asyncio.sleep(0.3)
        (task,) = gate._serving
        assert 0 < sent[0] < 40_000_000, "the rest waits in the buffers of the system"
        assert not task.done()
        for _ in range(200):  # and it goes on as soon as somebody reads
            assert await asyncio.wait_for(reader.read(65_536), 5)
        writer.transport.abort()


async def test_who_goes_away_in_the_middle_frees_the_server() -> None:
    """Also when the server says nothing at the moment, as with events that come now and then."""
    for quiet in (True, False):
        ended = asyncio.Event()

        async def talks(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, quiet: bool = quiet, ended: asyncio.Event = ended) -> None:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: 1\n\n" if not quiet else b"")
            with suppress(OSError):
                await reader.read()
            ended.set()

        async with _server(talks) as port, Gate(only_ports(lambda p=port: {p})) as gate:
            reader, writer = await _open(gate, _request(gate, f"GET http://127.0.0.1:{port}/"))
            if not quiet:
                await reader.readuntil(b"data: 1\n\n")
            else:
                await asyncio.sleep(0.05)
            writer.close()
            await asyncio.wait_for(ended.wait(), 2)
            await asyncio.sleep(0.05)
            assert not gate._serving


async def test_closing_the_gate_ends_everything_at_once() -> None:
    async with Site() as site:
        async with Gate(only_ports(lambda: {site.port})) as gate:
            live, live_out = await _socket(gate, site)
            events, events_out = await _open(gate, _request(gate, f"GET {site.address}/events"))
            await events.readuntil(b"first\n\n\r\n")
            waiting, waiting_out = await _open(gate)
            half, half_out = await _open(gate, b"GET http://127")
            await asyncio.sleep(0.05)
            assert len(gate._serving) == 4
            started = time.monotonic()
        assert time.monotonic() - started < 0.5 and not gate._serving
        for reader in (live, events, waiting, half):
            with suppress(ConnectionError):
                await asyncio.wait_for(reader.read(), 2)
            assert reader.at_eof() or reader.exception()
        with pytest.raises(OSError):
            await _open(gate)
        for writer in (live_out, events_out, waiting_out, half_out):
            writer.close()
        await asyncio.sleep(0.05)
        assert not site.live, "the server notices it too"


async def test_a_gate_ends_with_the_task_that_opened_it() -> None:
    opened: asyncio.Future[Gate] = asyncio.get_running_loop().create_future()

    async def owner() -> None:
        async with Gate(_anywhere) as gate:
            opened.set_result(gate)
            await asyncio.sleep(60)

    task = asyncio.create_task(owner())
    gate = await opened
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    with pytest.raises(OSError):
        await _open(gate)
    assert gate.port not in browser_gate._gates


async def test_very_long_heads_are_refused() -> None:
    async with Trap() as trap, Gate(_anywhere) as gate:
        first = f"GET http://127.0.0.1:{trap.port}/"
        for headers in ([f"X: {'a' * 70_000}"], [f"X{n}: {'a' * 1000}" for n in range(70)], [f"X: {'a' * 3_000_000}"]):
            assert (await _ask(gate, first, *headers))[0] == 431
        assert (await _ask(gate, f"{first}{'a' * 70_000}"))[0] == 431
        assert trap.came == []
        assert (await _ask(gate, first, f"Cookie: {'a' * 20_000}"))[0] == 200


async def test_no_more_connections_than_a_browser_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_gate, "MOST_CONNECTIONS", 3)
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        held = [await _socket(gate, site) for _ in range(3)]
        status, headers, _ = await _ask(gate, f"GET {site.address}/")
        assert status == 503 and headers[GATE_HEADER.lower()] == "busy"
        held[0][1].close()
        await asyncio.sleep(0.1)
        assert (await _ask(gate, f"GET {site.address}/"))[0] == 200
        for _, writer in held:
            writer.close()


async def test_a_connection_that_says_nothing_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_gate, "IDLE_SECONDS", 0.1)
    monkeypatch.setattr(browser_gate, "HALF_OPEN_SECONDS", 0.1)
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        for first in (b"", b"GET http://127.0.0.1/ HTTP/1.1\r\n", _request(gate, f"GET {site.address}/")):
            reader, writer = await _open(gate, first)
            with suppress(ConnectionError):
                await asyncio.wait_for(reader.read(), 2)
            writer.close()
        # But not a WebSocket: hot reload can be silent for hours
        reader, writer = await _socket(gate, site)
        await asyncio.sleep(0.3)
        site.push("still here")
        assert await asyncio.wait_for(read_frame(reader), 2) == "still here"
        writer.close()


async def test_a_tunnel_that_one_side_has_ended_does_not_stay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_gate, "HALF_OPEN_SECONDS", 0.2)

    async def stubborn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"last words: " + await reader.read())
        await asyncio.sleep(5)  # and never closes

    async with _server(stubborn) as port, Gate(only_ports(lambda: {port})) as gate:
        reader, writer = await _open(gate, _request(gate, f"CONNECT 127.0.0.1:{port}") + b"abc")
        assert (await _answer(reader))[0] == 200
        writer.write_eof()
        with suppress(ConnectionError):
            assert await asyncio.wait_for(reader.read(), 2) == b"last words: abc"
        await asyncio.sleep(0.05)
        assert not gate._serving
        writer.close()


# ---------------------------------------------------------------------------------------- what is noted


async def test_the_list_of_refusals_stays_short_and_holds_no_secrets() -> None:
    heard: list[Refused] = []
    async with Gate(only_ports(set), on_refused=heard.append) as gate:
        for _ in range(3):
            await _ask(gate, "GET http://127.0.0.1:7000/private?token=abc", "Cookie: sid=abc")
        for port in range(8001, 8151):
            await _ask(gate, f"CONNECT 127.0.0.1:{port}")
        await _ask(gate, "GET http://127.0.0.1:8150/")
        assert len(gate.refused) == 100 and len(heard) == 154 and heard[2].times == 3
        assert gate.refused[-1].port == 8150 and gate.refused[-1].kind == "request"
        assert abs(gate.refused[-1].at - time.time()) < 5 and "abc" not in str(heard)


def test_the_words_of_a_refusal_are_those_of_the_browser_tool() -> None:
    tool = Path(browser_gate.__file__).parents[1] / "tools" / "browser_pages.py"
    assert ONLY_THESE in tool.read_text("utf-8")
    line = Refused("cdn.example.test", 443, "tunnel", ONLY_THESE, 0.0).line()
    assert line == "blocked cdn.example.test: only the project and allowed local servers can be reached"
    assert Refused("::1", 3000, "request", ONLY_THESE, 0.0).place == "[::1]:3000"


async def test_a_listener_that_fails_does_not_open_the_gate() -> None:
    def fails(_note: Refused) -> None:
        raise RuntimeError

    async with Trap() as trap, Gate(only_ports(set), on_refused=fails) as gate:
        assert (await _ask(gate, f"GET http://127.0.0.1:{trap.port}/"))[0] == 403 and trap.came == []


# ---------------------------------------------------------------------------------------- what the browser is told


async def test_the_browser_is_told_to_send_everything_to_the_gate() -> None:
    async with Gate(_anywhere) as gate:
        assert context_options(gate) == {"proxyServer": f"http://127.0.0.1:{gate.port}", "proxyBypassList": "<-loopback>"}
        assert gate.address == f"127.0.0.1:{gate.port}" and gate.ready_url.startswith(f"http://{gate.address}/")
    assert fetch_options() == {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}
    names = [flag.partition("=")[0] for flag in CHROMIUM_FLAGS]
    assert len(names) == len(set(names)), "Chromium takes only the last one of each"
    assert "--proxy-bypass-list=<-loopback>" in CHROMIUM_FLAGS and "--no-proxy-server" not in names


def test_the_pages_for_the_real_browser_name_nobody_outside() -> None:
    import re

    allowed = {"127.0.0.1", "localhost", "outside.test", "192.0.2.1", "2130706433", "0x7f.1", "::1", "::ffff:127.0.0.1", "0.0.0.0", "169.254.169.254"}
    text = "".join([*gate_pages.TRIES.values(), gate_pages._IN_WORKER, gate_pages._HELP])
    hosts = {host.strip("[]") for host in re.findall(r"(?:https?|wss?)://(\[[^]]+\]|[^/:\"'\s]+)", text)}
    assert hosts <= allowed
    assert set(gate_pages.TRIES) >= {"/outside", "/port", "/redirect", "/socket", "/worker", "/address", "/file"}


@pytest.mark.parametrize(
    ("raw", "plain"),
    [
        ("LocalHost.", "localhost"), ("[::1]", "::1"), ("0:0:0:0:0:0:0:1", "::1"), ("0x7F.1", "127.0.0.1"), ("017700000001", "127.0.0.1"),
        ("[::ffff:7f00:1]", "127.0.0.1"), ("127.0.0.1.", "127.0.0.1"), ("1.2.3", "1.2.0.3"), ("xn--bcher-kva.test", "xn--bcher-kva.test"),
        ("256.1.1.1", ""), ("1.2.3.4.5", ""), ("08.1", ""), ("a.1", ""), ("4294967296", ""), ("fe80::1%eth0", ""), ("a..b", ""), ("", ""), (".", ""),
        ("localhost..", ""), ("b\u00fccher.test", ""), ("\uff11\uff12\uff17.0.0.1", ""), ("\u212aelvin", ""), ("a b", ""), ("a/b", ""), ("a@b", ""), ("x" * 64, ""),
    ],
)  # fmt: skip
def test_a_host_has_one_spelling(raw: str, plain: str) -> None:
    assert plain_host(raw) == plain
