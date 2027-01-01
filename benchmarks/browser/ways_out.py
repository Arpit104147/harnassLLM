"""Question g: does everything that a page sends go through the gate, and nothing round it?

Two lists answer it. The gate writes down who came to it. The servers write down from which port each visit came, and the
gate knows from which ports it went on itself. A visit from any other port went round the gate.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
from collections.abc import Callable
from contextlib import ExitStack, suppress
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, urlencode

from benchmarks.browser import wire
from benchmarks.browser.gate import Gate
from benchmarks.browser.kit import Kit, show
from benchmarks.browser.server import Site
from harnass.runtime.devtools import BrowserError

_SECRET = "trial:key"
#: What is tried to keep a video call from going round the gate
WEBRTC_TRIES: dict[str, tuple[str, ...]] = {
    "nothing": (),
    "--force-webrtc-ip-handling-policy": ("--force-webrtc-ip-handling-policy=disable_non_proxied_udp",),
    "--webrtc-ip-handling-policy": ("--webrtc-ip-handling-policy=disable_non_proxied_udp",),
}
_WITHOUT_CALLS = "for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel']) delete globalThis[name];"


class _Servers:
    """The three places that a page wants to reach: one for data, one for WebSockets, and one that is only warmed up."""

    def __init__(self, probes: Site) -> None:
        self.page, self.other, self.sockets, self.warm = probes, Site(), Site(), Site()
        self._stack = ExitStack()

    def __enter__(self) -> Self:
        for site in (self.other, self.sockets, self.warm):
            self._stack.enter_context(site)
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self._stack.__exit__(kind, error, trace)

    def all(self) -> dict[str, Site]:
        return {"page": self.page, "other": self.other, "sockets": self.sockets, "warm": self.warm}

    def forget(self) -> None:
        for site in self.all().values():
            site.forget()

    def address(self, who: str, only: str = "") -> str:
        file = (self.page.root / "tools.html").as_uri() if self.page.root else ""
        asked = {"who": who, "other": self.other.port, "sockets": self.sockets.port, "warm": self.warm.port, "file": file, "only": only}
        return f"{self.page.address}/gate.html?{urlencode(asked)}"


async def ways_out(kit: Kit, name: str) -> dict[str, Any]:
    """All parts of question g for one engine."""
    found: dict[str, Any] = {}
    parts: dict[str, Callable[..., Any]] = {"through_one_gate": _one_gate}
    if name != "lightpanda":
        parts |= {
            "without_chromes_question_about_the_local_network": _one_gate_no_question, "two_spaces_two_gates": _two_gates,
            "gate_that_asks_for_a_password": _with_password, "password_in_the_address": _password_in_address, "video_call": _video_call,
            "a_file_address": _file_address,
        }  # fmt: skip
    else:
        parts["password_in_the_address"] = _password_in_address
    with _Servers(kit.probes) as servers:
        for title, part in parts.items():
            servers.forget()
            try:
                async with asyncio.timeout(150):
                    found[title] = await part(kit, name, servers)
            except Exception as exc:  # one part that breaks says so, and the others get their turn
                found[title] = {"error": f"{type(exc).__name__}: {exc}"[:1500]}
    return found


def _space(gate: Gate) -> dict[str, str]:
    """A space whose only way out is the gate, also to this computer itself, which Chromium otherwise always reaches directly."""
    return {"proxyServer": gate.address, "proxyBypassList": "<-loopback>"}


async def _probe(tab: wire.Session, url: str) -> dict[str, str]:
    """Open the page that tries every way out, and return what the page itself saw."""
    await show(tab, url)
    try:
        return await tab.evaluate("window.finished", wait=15.0) or {}
    except BrowserError:  # one way never ended
        return {**(await tab.evaluate("window.results") or {}), "the_page": "it did not finish"}


async def _one_gate(kit: Kit, name: str, servers: _Servers, flags: tuple[str, ...] = ()) -> dict[str, Any]:
    with Gate() as gate:
        if name == "lightpanda":
            async with kit.started(name, flags=("--http-proxy", f"http://{gate.address}")) as engine:
                saw = await _probe(await engine.tab(), servers.address("a"))
        else:
            async with kit.started(name, flags=flags) as engine:
                saw = await _probe(await engine.tab(await engine.space(**_space(gate))), servers.address("a"))
        return judge_ways(saw, gate, servers)


async def _one_gate_no_question(kit: Kit, name: str, servers: _Servers) -> dict[str, Any]:
    """New versions of Chrome ask before a page may reach the local network. Behind a gate every address may look like that."""
    off = "--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessChecksWebSockets,LocalNetworkAccessChecksWebRTC"
    return await _one_gate(kit, name, servers, (off,))


def judge_ways(saw: dict[str, str], gate: Gate, servers: Any) -> dict[str, Any]:
    """For each way out: came it to the gate, came it to a server round the gate, and what did the page see."""
    came = list(gate.came)
    strangers = {place: [port for port in site.connected if port not in gate.ports] for place, site in servers.all().items()}
    round_it = {(place, entry["path"]) for place, site in servers.all().items() for entry in site.asked if entry["from"] not in gate.ports}
    tunnels = {(entry["host"], entry["port"]) for entry in came if entry["way"] == "tunnel"}
    plain = {(entry["host"], entry["path"]) for entry in came if entry["way"] != "tunnel"}
    ports = {place: site.port for place, site in servers.all().items()}

    def at_gate(way: str) -> bool:
        if way in ("websocket", "websocket_localhost"):
            host = "localhost" if way.endswith("localhost") else "127.0.0.1"
            return (host, ports["sockets"]) in tunnels or (host, "/echo") in plain
        if way == "https":
            return ("127.0.0.1", ports["other"]) in tunnels
        if way == "preconnect":
            return any(entry["port"] == ports["warm"] for entry in came)
        path = "/events" if way == "events" else f"/seen/{way}"
        return any(known == path for _, known in plain)

    def outside(way: str) -> bool:
        if way in ("websocket", "websocket_localhost"):
            return bool(strangers["sockets"])
        if way == "preconnect":
            return bool(strangers["warm"])
        return ("other", "/events" if way == "events" else f"/seen/{way}") in round_it

    ways = {}
    for way, said in {"page": "ok: shown", **saw}.items():
        if way in ("file_fetch", "file_frame", "name_lookup", "the_page"):
            ways[way] = {"page_saw": said}  # no proxy is ever asked about these
        else:
            through = any(path == "/gate.html" for _, path in plain) if way == "page" else at_gate(way)
            beside = bool(strangers["page"]) if way == "page" else outside(way)
            silent = way == "preconnect" and any(entry["way"] == "nothing said" for entry in came)
            where = "round the gate" if beside else "through the gate" if through else "perhaps a silent visit to the gate" if silent else "nowhere"
            ways[way] = {"came": where, "page_saw": said}
    return {
        "nothing_went_round": not any(strangers.values()), "ways": ways,
        "strangers": {place: len(found) for place, found in strangers.items() if found},
        "at_the_gate": sorted({f"{entry['way']} {entry['host']}:{entry['port']}{entry['path']}" for entry in came})[:60],
    }  # fmt: skip


async def _two_gates(kit: Kit, name: str, servers: _Servers) -> dict[str, Any]:
    """Two spaces at the same time, each with a gate of its own."""
    only = "fetch,image,events,worker,websocket"
    with Gate() as first, Gate() as second:
        async with kit.started(name) as engine:
            tabs = [await engine.tab(await engine.space(**_space(gate))) for gate in (first, second)]
            saw = await asyncio.gather(*(_probe(tab, servers.address(who, only)) for tab, who in zip(tabs, "ab", strict=True)))
        named = [
            sorted({who for entry in gate.came for who in parse_qs(entry.get("query", "")).get("who", [])}) for gate in (first, second)
        ]
        strangers = [port for site in servers.all().values() for port in site.connected if port not in first.ports | second.ports]
        tunnels = [sum(entry["way"] == "tunnel" for entry in gate.came) for gate in (first, second)]
    return {"each_uses_its_own": named == [["a"], ["b"]] and not strangers and all(tunnels), "who_came": named, "tunnels": tunnels, "pages_saw": saw}


async def _with_password(kit: Kit, name: str, servers: _Servers) -> dict[str, Any]:
    """The gate asks who is there, and the app answers over the connection to the browser (`Fetch.authRequired`)."""
    user, _, key = _SECRET.partition(":")
    asked: list[str] = []
    answers: list[asyncio.Future[Any]] = []
    with Gate(_SECRET) as gate:
        async with kit.started(name) as engine:
            tab = await engine.tab(await engine.space(**_space(gate)))

            def hear(event: str, data: dict[str, Any]) -> None:
                if event == "Fetch.requestPaused":
                    answers.append(asyncio.ensure_future(tab.send("Fetch.continueRequest", requestId=data["requestId"])))
                elif event == "Fetch.authRequired":
                    asked.append(f"{data['authChallenge'].get('source')} {data['request']['url'].split('?')[0]}")
                    said = {"response": "ProvideCredentials", "username": user, "password": key}
                    answers.append(asyncio.ensure_future(tab.send("Fetch.continueWithAuth", requestId=data["requestId"], authChallengeResponse=said)))

            tab.on_event = hear
            await tab.send("Fetch.enable", handleAuthRequests=True, patterns=[{"urlPattern": "*"}])
            saw = await _probe(tab, servers.address("a"))
            await asyncio.gather(*answers, return_exceptions=True)
        found = judge_ways(saw, gate, servers)
        refused = sorted({f"{entry['way']} {entry['host']}:{entry['port']}{entry['path']}" for entry in gate.came if not entry["known"]})
    return {"times_asked": len(asked), "asked_for": list(dict.fromkeys(asked))[:20], "came_without_a_password": refused[:40], **found}


async def _password_in_address(kit: Kit, name: str, servers: _Servers) -> dict[str, Any]:
    """The short way, if it works: name and password as a part of the proxy's address."""
    only = "fetch,websocket,worker,events"
    with Gate(_SECRET) as gate:
        full = f"http://{_SECRET}@{gate.address}"
        if name == "lightpanda":
            async with kit.started(name, flags=("--http-proxy", full)) as engine:
                saw = await _probe(await engine.tab(), servers.address("a", only))
        else:
            async with kit.started(name) as engine:
                space = await engine.space(proxyServer=full, proxyBypassList="<-loopback>")
                saw = await _probe(await engine.tab(space), servers.address("a", only))
        known = [entry for entry in gate.came if entry["known"] and entry["way"] != "nothing said"]
    return {"works": len(known) >= 4 and all(said.startswith("ok") for said in saw.values()), "with_password": len(known), "page_saw": saw}


async def _file_address(kit: Kit, name: str, servers: _Servers) -> dict[str, Any]:
    """A proxy never sees `file:`. Does a space with a gate open such an address when the app, or a page, asks for it?"""
    place = (kit.probes.root / "tools.html").as_uri() if kit.probes.root else ""
    with Gate() as gate:
        async with kit.started(name) as engine:
            tab = await engine.tab(await engine.space(**_space(gate)))
            try:
                await show(tab, place)
                by_app = await tab.evaluate("document.title")
            except BrowserError as exc:
                by_app = f"refused: {exc}"
            await show(tab, servers.address("a", "fetch"))
            await tab.evaluate(f"location.href = {json.dumps(place)}; 1")
            await asyncio.sleep(1.0)
            by_page = await tab.evaluate("document.title")
    return {"opened_by_the_app": by_app, "opened_by_a_page": by_page}


# ---------------------------------------------------------------------------------------- the video call


class _Calls(threading.Thread):
    """Waits on one UDP port for the questions of a video call, and remembers who sent them."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("0.0.0.0", 0))
        self.port = int(self.socket.getsockname()[1])
        self.heard: list[str] = []

    def run(self) -> None:
        with suppress(OSError):
            while True:
                data, sender = self.socket.recvfrom(2048)
                if data:
                    self.heard.append(sender[0])

    def stop(self) -> None:
        with suppress(OSError):
            self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()


def _own_address() -> str:
    """The address of this computer in its network. Nothing is sent to find it out."""
    with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # an address that is kept for examples
        return str(probe.getsockname()[0])
    return "127.0.0.1"


async def _video_call(kit: Kit, name: str, servers: _Servers) -> dict[str, Any]:
    """Which option keeps a video call inside. The first try, without any, has to show that one gets out at all."""
    found: dict[str, Any] = {}
    tries: dict[str, tuple[tuple[str, ...], bool, bool]] = {title: (flags, False, False) for title, flags in WEBRTC_TRIES.items()}
    tries["a line in the profile's settings"] = ((), True, False)
    tries["the page's functions taken away"] = ((), False, True)
    for title, (flags, in_profile, taken_away) in tries.items():
        servers.forget()
        calls = _Calls()
        calls.start()
        try:
            with Gate() as gate:
                before = _write_policy if in_profile else None
                async with asyncio.timeout(40), kit.started(name, flags=flags, prepare=before) as engine:
                    tab = await engine.tab(await engine.space(**_space(gate)))
                    if taken_away:
                        await tab.send("Page.enable")
                        await tab.send("Page.addScriptToEvaluateOnNewDocument", source=_WITHOUT_CALLS)
                    asked = urlencode([("udp", calls.port), ("tcp", servers.other.port), ("ip", "127.0.0.1"), ("ip", _own_address())])
                    await show(tab, f"{servers.page.address}/webrtc.html?{asked}")
                    saw = await tab.evaluate("window.finished", wait=15.0)
                direct = [port for port in servers.other.connected if port not in gate.ports]
                found[title] = {
                    "udp_packets_outside": len(calls.heard), "tcp_connections_outside": len(direct),
                    "tcp_at_the_gate": sum(entry["port"] == servers.other.port for entry in gate.came),
                    "kept_inside": not calls.heard and not direct, "page_saw": saw,
                }  # fmt: skip
        except (BrowserError, OSError, TimeoutError) as exc:
            found[title] = {"error": f"{type(exc).__name__}: {exc}"[:800]}
        finally:
            calls.stop()
    return found


def _write_policy(profile: Path) -> None:
    """The same rule as the option, as a line in the settings of an empty profile."""
    (profile / "Default").mkdir(parents=True, exist_ok=True)
    (profile / "Default" / "Preferences").write_text(json.dumps({"webrtc": {"ip_handling_policy": "disable_non_proxied_udp"}}), "utf-8")
