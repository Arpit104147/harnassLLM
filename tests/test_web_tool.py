"""Tests for Phase 3 user-gated `web` tool (`ddgs` search + `trafilatura` bounded reader)."""

import asyncio
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.models import LoadedModelInfo, SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions import PermissionManager
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import WebTools, attach_phase2_tools, build_phase2_bundle
from harnass.tools import stack_exchange
from harnass.tools import web as web_module
from tests.fakes.pdf import make_pdf


def _build_html_article(num_paragraphs: int = 140) -> str:
    paras = "\n".join(
        f"<p>Section paragraph {i}: detailed documentation explaining FastAPI async lifecycle hook #{i}.</p>"
        for i in range(1, num_paragraphs + 1)
    )
    return (
        "<!doctype html><html><head><title>FastAPI Lifespan Docs</title></head>"
        "<body><nav>Navigation Links</nav><main><article>"
        "<h1>Lifespan Events Guide</h1>"
        f"{paras}"
        "</article></main><footer>Copyright Footer</footer></body></html>"
    )


async def test_web_tool_strict_offline_gating_and_ssrf_blocks(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    perms = PermissionManager(layout.global_config_dir / "permissions.db")
    await perms.initialize()
    web = WebTools(
        config=cfg,
        layout=layout,
        permissions=perms,
        search_fn=lambda q, n: [{"title": "Should not run", "href": "https://example.org", "body": q}],
    )

    try:
        sess_off = SessionInfo(
            id="s_off",
            workspace_root=str(ws),
            title="Web Off",
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            web_enabled=False,
        )
        res_off = await web.web(
            sess_off, ToolCall(id="w1", name="web", arguments={"target": "python asyncio"})
        )
        assert res_off.ok is False
        assert "currently OFF" in (res_off.error or "")

        sess_on = sess_off.model_copy(update={"id": "s_on", "web_enabled": True})
        for blocked_url in (
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://localhost:1234/v1/models",
            "http://127.0.0.1:8765/health",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5/internal",
        ):
            res = await web.web(
                sess_on, ToolCall(id="ssrf", name="web", arguments={"target": blocked_url})
            )
            assert res.ok is False, f"Expected SSRF/scheme block on {blocked_url}"
    finally:
        await perms.close()


async def test_web_search_ddgs_formatting_and_secret_scrub(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    perms = PermissionManager(layout.global_config_dir / "permissions.db")
    await perms.initialize()

    seen_queries: list[str] = []

    def fake_search(query: str, max_results: int):
        seen_queries.append(query)
        return [
            {
                "title": "Trafilatura Docs",
                "href": "https://trafilatura.readthedocs.io/en/latest/",
                "body": "Extract clean markdown; avoid hardcoding sk-proj-supersecret123456.",
            },
            # A link of the search engine's own page, which nobody can open
            {"title": "Dead end", "href": "/go/v1/aHR0cHM6Ly9leGFtcGxl", "body": "Nowhere to go."},
        ]

    web = WebTools(config=cfg, layout=layout, permissions=perms, search_fn=fake_search)
    sess = SessionInfo(
        id="s_search",
        workspace_root=str(ws),
        title="Search",
        provider=ProviderType.LM_STUDIO,
        active_model_id="google/gemma-4-26b-a4b-qat",
        web_enabled=True,
    )
    try:
        # Colon in plain query ("asyncio: TaskGroup") must search rather than reject scheme
        res = await web.web(
            sess,
            ToolCall(id="q1", name="web", arguments={"target": "asyncio: TaskGroup docs"}),
        )
        assert res.ok is True
        assert seen_queries == ["asyncio: TaskGroup docs"]
        assert "https://trafilatura.readthedocs.io/en/latest/" in res.output
        assert "Dead end" not in res.output and "/go/v1/" not in res.output
        assert "sk-proj-supersecret123456" not in res.output
        assert "[REDACTED_API_KEY]" in res.output
    finally:
        await perms.close()


async def test_web_fetch_trafilatura_fallback_windowing_and_scratch_cache(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        web_line_cap=80,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    perms = PermissionManager(layout.global_config_dir / "permissions.db")
    await perms.initialize()

    fetch_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal fetch_calls
        fetch_calls += 1
        if "minimal" in str(req.url):
            return httpx.Response(
                200,
                content=b"<html><head><title>Short</title></head><body><div><b>Tiny</b> snippet</div></body></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(
            200,
            content=_build_html_article(140).encode("utf-8"),
            headers={"content-type": "text/html"},
        )

    sess = SessionInfo(
        id="s_fetch",
        workspace_root=str(ws),
        title="Fetch",
        provider=ProviderType.LM_STUDIO,
        active_model_id="google/gemma-4-26b-a4b-qat",
        web_enabled=True,
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            web = WebTools(config=cfg, layout=layout, permissions=perms, http_client=client)

            url = "https://docs.example.org/fastapi/lifespan"
            page1 = await web.web(
                sess, ToolCall(id="f1", name="web", arguments={"target": url, "start_line": 1})
            )
            assert page1.ok is True
            assert fetch_calls == 1
            assert "(lines 1-80 of" in page1.output
            assert page1.scratch_path is not None
            assert Path(page1.scratch_path).exists()
            assert "start=81" in page1.output

            # Page 2 reads from scratch cache without triggering second HTTP download
            page2 = await web.web(
                sess, ToolCall(id="f2", name="web", arguments={"target": url, "start_line": 81})
            )
            assert page2.ok is True
            assert fetch_calls == 1
            assert "(lines 81-" in page2.output

            # Minimal HTML fallback via BeautifulSoup + markdownify
            mini = await web.web(
                sess, ToolCall(id="f3", name="web", arguments={"target": "https://docs.example.org/minimal"})
            )
            assert mini.ok is True
            assert "Tiny" in mini.output
    finally:
        await perms.close()


async def test_agent_loop_web_schema_gating_on_vs_off(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    bundle = build_phase2_bundle(cfg, layout, auto_allow_workspace_edits=True)
    await bundle.initialize()
    bundle.for_workspace(ws).web_tools._search_fn = lambda q, _n: [
        {"title": "Result", "href": "https://docs.example.org/page", "body": f"Found {q}"}
    ]

    class _WebModelAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []
            self.calls = 0

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            self.calls += 1
            if self.calls in (1, 3):
                yield ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": f"wc_{self.calls}",
                            "function": {"name": "web", "arguments": '{"target":"ruff flags"}'},
                        }
                    ],
                )
            else:
                yield ProviderStreamChunk(content_delta="Done.")

    adapter = _WebModelAdapter()
    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            web_enabled=False,
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        attach_phase2_tools(loop, lambda: sess, bundle, store)

        # Turn 1: web OFF -> omits `web` & blocks unauthorized web call
        ev1 = [ev async for ev in loop.run_turn(session=sess, user_text="Search ruff")]
        offline_names = [t["function"]["name"] for t in adapter.requests[0].tools]
        assert offline_names == ["read", "edit", "search", "run", "explore"]
        tr1 = next(e for e in ev1 if e.type == "tool_result")
        assert tr1.data["ok"] is False and "currently OFF" in tr1.data["error"]

        # Turn 2: toggle Web ON -> appends `web` & search executes
        sess = await store.update_session_settings(sess.id, web_enabled=True)
        ev2 = [ev async for ev in loop.run_turn(session=sess, user_text="Search ruff now")]
        online_names = [t["function"]["name"] for t in adapter.requests[2].tools]
        assert online_names == ["read", "edit", "search", "run", "explore", "web"]
        tr2 = next(e for e in ev2 if e.type == "tool_result")
        assert tr2.data["ok"] is True and "Found ruff flags" in tr2.data["output"]
    finally:
        await bundle.close()
        await store.close()


async def test_web_fetch_blocks_ssrf_redirects(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    perms = PermissionManager(layout.global_config_dir / "permissions.db")
    await perms.initialize()

    requested_hosts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        requested_hosts.append(req.url.host or "")
        if req.url.path == "/evil-redirect":
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data"}
            )
        if req.url.path == "/good-redirect":
            return httpx.Response(302, headers={"location": "https://docs.example.org/final"})
        return httpx.Response(
            200,
            content=b"<html><body><p>Safe destination page content.</p></body></html>",
            headers={"content-type": "text/html"},
        )

    sess = SessionInfo(
        id="s_redir",
        workspace_root=str(ws),
        title="Redirect Test",
        provider=ProviderType.LM_STUDIO,
        active_model_id="google/gemma-4-26b-a4b-qat",
        web_enabled=True,
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            web = WebTools(config=cfg, layout=layout, permissions=perms, http_client=client)
            blocked = await web.web(
                sess,
                ToolCall(
                    id="r1",
                    name="web",
                    arguments={"target": "https://docs.example.org/evil-redirect"},
                ),
            )
            assert blocked.ok is False
            assert "Blocked" in (blocked.error or "")
            assert "169.254.169.254" not in requested_hosts

            allowed = await web.web(
                sess,
                ToolCall(
                    id="r2",
                    name="web",
                    arguments={"target": "https://docs.example.org/good-redirect"},
                ),
            )
            assert allowed.ok is True
            assert "Safe destination" in allowed.output
    finally:
        await perms.close()


_PUBLIC = "93.184.216.34"


class _Internet:
    """Stands in for looking up names and for every website, below everything that `web` does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *lookups: list[str] | OSError, wait_s: float = 0) -> None:
        self.lookups = list(lookups) or [[_PUBLIC]]
        self.wait_s = wait_s
        self.requests: list[httpx.Request] = []
        self.unreachable: set[str] = set()
        self.sent = 0
        self.page = [b"<html><body><p>Safe page.</p></body></html>"]
        self.headers = {"content-type": "text/html"}
        monkeypatch.setattr(socket, "getaddrinfo", self._look_up)
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", self._answer)

    def _look_up(self, _host: object, port: object, *_args: object, **_kwargs: object) -> list[tuple]:
        time.sleep(self.wait_s)
        found = self.lookups.pop(0) if len(self.lookups) > 1 else self.lookups[0]
        if isinstance(found, OSError):
            raise found
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 0)) for address in found]

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host in self.unreachable:
            raise httpx.ConnectError("no route")
        return httpx.Response(200, headers=self.headers, stream=_Counted(self))


class _Counted(httpx.AsyncByteStream):
    def __init__(self, internet: _Internet) -> None:
        self._internet = internet

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self._internet.page:
            self._internet.sent += len(part)
            yield part


@pytest.fixture
async def read_page(tmp_path: Path) -> AsyncIterator[Callable[[str], Awaitable[ToolExecutionResult]]]:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    perms = PermissionManager(layout.global_config_dir / "permissions.db")
    await perms.initialize()
    session = SessionInfo(
        id="s", workspace_root=str(tmp_path), title="", provider=ProviderType.LLAMA_CPP, active_model_id="m",
        web_enabled=True,
    )  # fmt: skip
    web = WebTools(config=cfg, layout=layout, permissions=perms)
    yield lambda url: web.web(session, ToolCall(id="c", name="web", arguments={"target": url}))
    await perms.close()


async def test_a_huge_page_is_not_read_to_the_end(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    internet = _Internet(monkeypatch)
    internet.page = [b"<p>word</p>" * 6_000] * 500
    assert (await read_page("https://example.org/")).ok
    assert internet.sent < 5_000_000, "it has to stop at 4 MB"


async def test_a_page_that_is_packed_twice_is_refused(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    # Packed again and again, a few kilobytes can become more than the memory holds
    internet = _Internet(monkeypatch)
    internet.headers["content-encoding"] = "gzip, gzip"
    assert not (await read_page("https://example.org/")).ok and internet.sent == 0


async def test_looking_up_a_name_does_not_hold_up_the_app(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    _Internet(monkeypatch, wait_s=0.5)
    reading = asyncio.create_task(read_page("https://example.org/"))
    longest = 0.0
    while not reading.done():
        started = time.monotonic()
        await asyncio.sleep(0.01)
        longest = max(longest, time.monotonic() - started)
    assert (await reading).ok and longest < 0.4


async def test_a_name_cannot_change_its_address_after_the_check(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    internet = _Internet(monkeypatch, [_PUBLIC], ["127.0.0.1"])
    assert (await read_page("https://example.org:8443/page")).ok
    (request,) = internet.requests
    assert request.url.host == _PUBLIC, "it goes to the address that was checked, not to the name"
    assert request.headers["host"] == "example.org:8443"
    assert request.extensions["sni_hostname"] == "example.org", "the certificate still has to fit the name"


@pytest.mark.parametrize("own", ["127.0.0.1", "192.168.1.1", "169.254.169.254", "100.101.102.103", "::1", "fd00::1", "::ffff:10.0.0.1", "::ffff:100.64.0.1"])
async def test_a_name_with_an_address_in_the_own_network_is_refused(
    monkeypatch: pytest.MonkeyPatch, read_page, own: str
) -> None:
    internet = _Internet(monkeypatch, [_PUBLIC, own])
    result = await read_page("https://example.org/")
    assert not result.ok and own in result.error and not internet.requests


async def test_a_name_that_is_not_found_is_not_tried(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    # Its next lookup could lead into the own network, and nobody would check that one
    internet = _Internet(monkeypatch, socket.gaierror("not known"), ["127.0.0.1"])
    result = await read_page("https://example.org/")
    assert not result.ok and "example.org" in result.error and not internet.requests


async def test_the_next_address_is_tried_when_one_does_not_answer(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    internet = _Internet(monkeypatch, ["2606:4700::1", _PUBLIC])
    internet.unreachable.add("2606:4700::1")
    assert (await read_page("https://example.org/")).ok
    assert [request.url.host for request in internet.requests] == ["2606:4700::1", _PUBLIC]


async def test_a_proxy_gets_the_name(monkeypatch: pytest.MonkeyPatch, read_page) -> None:
    # Behind a proxy this computer often cannot look up names itself
    internet = _Internet(monkeypatch, socket.gaierror("not known"))
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.8:3128")
    assert (await read_page("https://example.org/")).ok
    assert [request.url.host for request in internet.requests] == ["example.org"]


def test_a_search_asks_the_next_engine_when_the_links_lead_nowhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """All 8 results of one engine had an address like `/go/v1/…`, and the question stayed without a page."""
    dead = [{"title": f"Good title {n}", "href": f"/go/v1/AT7HQ{n}", "body": "…"} for n in range(8)]
    pages = [{"title": f"Page {n}", "href": f"https://example.org/{n}", "body": "…"} for n in range(9)]
    asked: list[str] = []

    class Engines:
        gives: dict[str, object] = {}

        def __init__(self, timeout: int) -> None:
            self.timeout = timeout

        def __enter__(self) -> "Engines":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def text(self, query: str, *, max_results: int, backend: str) -> list[dict[str, str]]:
            asked.append(backend)
            given = self.gives.get(backend, RuntimeError("No results found."))
            if isinstance(given, Exception):
                raise given
            return given[:max_results]  # type: ignore[index]

    monkeypatch.setattr("ddgs.DDGS", Engines)
    first, second, third, last = web_module._ENGINES

    Engines.gives = {first: dead, second: pages[:2], third: pages[1:4]}
    found = web_module._sync_ddgs_search("postgres serializable", 6)
    assert [r["href"][-1] for r in found] == ["0", "1", "2", "3"] and asked == [first, second, third]

    asked.clear()
    Engines.gives = {first: pages}
    assert len(web_module._sync_ddgs_search("postgres serializable", 6)) == 6 and asked == [first]

    Engines.gives = {last: pages[:1]}  # one page is better than none
    assert len(web_module._sync_ddgs_search("postgres serializable", 6)) == 1

    Engines.gives = {}
    with pytest.raises(RuntimeError, match="No results"):
        web_module._sync_ddgs_search("postgres serializable", 6)


async def test_a_question_of_stack_overflow_is_read_over_the_official_interface(tmp_path: Path) -> None:
    """The page itself answers every program with 403."""
    asked: list[httpx.URL] = []
    reply: dict[str, object] = {
        "items": [{
            "title": "How do I stop a &quot;StreamingResponse&quot;?", "body": "<p>My server goes on.</p>", "score": 12,
            "creation_date": 1600000000, "last_activity_date": 1700000000,
            "answers": [
                {"body": "<p>Restart it.</p>", "score": 90, "is_accepted": False, "last_activity_date": 1650000000},
                {"body": "<p>Look at this:</p><pre><code>await request.is_disconnected()</code></pre>", "score": 41,
                 "is_accepted": True, "last_activity_date": 1690000000},
            ],
        }]
    }  # fmt: skip

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        if request.url.host != "api.stackexchange.com":
            return httpx.Response(403)
        return httpx.Response(200, json=reply)

    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    web = WebTools(
        config=HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global"),
        layout=layout,
        permissions=PermissionManager(tmp_path / "permissions.db"),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )
    page = "https://stackoverflow.com/questions/4660142/how-do-i-stop-it"
    text, kind = await web.fetch_page(page)
    assert text.startswith('# How do I stop a "StreamingResponse"?') and "My server goes on." in text
    assert text.index("## Accepted answer, 41 votes, 2023-07-22") < text.index("## Answer, 90 votes, 2022-04-15")
    assert "await request.is_disconnected()" in text
    assert web_module.page_date(text, kind, page) == "2023-07-22"
    assert [u.params["site"] for u in asked] == ["stackoverflow.com"]

    reply["items"] = []  # no such question, or no more questions today: then the page is tried
    with pytest.raises(httpx.HTTPStatusError):
        await web.fetch_page("https://unix.stackexchange.com/q/77")
    assert asked[-1].host == "unix.stackexchange.com" and asked[-2].params["site"] == "unix.stackexchange.com"


@pytest.mark.parametrize("url", [
    "https://stackoverflow.com/tags", "https://stackoverflow.co/questions/12", "https://example.org/questions/12",
    "https://stackoverflow.com/users/22656", "https://notstackoverflow.com/questions/12",
])  # fmt: skip
def test_other_pages_are_read_as_they_are(url: str) -> None:
    assert stack_exchange.api_address(url) is None


def test_the_day_of_a_page_is_what_the_page_says() -> None:
    page = '<html><head><meta property="article:modified_time" content="2026-07-15T08:00:00Z"></head><body>{}</body></html>'
    text = "<p>In 2019 the record was 28 percent, and on 3 May 2020 it was 29 percent.</p>"
    day = web_module.page_date
    assert day(page.format(text), "text/html; charset=utf-8", "https://example.org/a") == "2026-07-15"
    assert day(f"<html><body>{text}</body></html>", "text/html", "https://example.org/a") == ""  # no guess from the text
    assert day(text, "text/plain", "https://example.org/a") == "" and day("", "", "https://example.org/a") == ""


def _web(tmp_path: Path, answer: Callable[[httpx.Request], httpx.Response]) -> WebTools:
    return WebTools(
        config=HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global"),
        layout=WorkspaceLayout(tmp_path, tmp_path / ".global"),
        permissions=PermissionManager(tmp_path / "permissions.db"),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )


async def test_a_pdf_on_the_web_is_read_and_a_picture_is_named(tmp_path: Path) -> None:
    """Both went to the model as raw bytes, and the step said that it had worked."""
    files = {
        "/paper": (make_pdf(["The first page says that B-trees are balanced.", "The second page names the 4719 tests."]), "application/pdf"),
        "/cat": (b"\x89PNG\r\n\x1a\n" + bytes(200), "image/png"),
        "/tool": (b"\x7fELF" + bytes(200), "text/html"),
    }
    web = _web(tmp_path, lambda r: httpx.Response(200, content=files[r.url.path][0], headers={"content-type": files[r.url.path][1]}))
    text, kind = await web.fetch_page("https://example.org/paper")
    assert kind == "text/markdown" and "## Page 2" in text and "names the 4719 tests" in text
    for path, named in (("cat", "image/png"), ("tool", "text/html")):
        with pytest.raises(ValueError, match=rf"without readable text \({named}\)"):
            await web.fetch_page(f"https://example.org/{path}")


@pytest.mark.parametrize(
    ("head", "letters", "server"),
    [
        ('<meta charset="iso-8859-1">', "latin-1", "text/html"),
        ('<META http-equiv="Content-Type" content="text/html; charset=windows-1251">', "cp1251", "text/html"),
        ("", "utf-8", "text/html"),
        ("", "cp1252", "text/html"),  # says nothing at all
        ("", "latin-1", "text/html; charset=ISO-8859-1"),
        ('<meta charset="made-up">', "utf-8", "text/html"),
        ("", "utf-8-sig", "text/html"),
        ("", "utf-16", "text/html"),
    ],
)
async def test_a_page_keeps_its_letters(tmp_path: Path, head: str, letters: str, server: str) -> None:
    said = "Привет, мир" if letters == "cp1251" else "Straße nach München"
    page = f"<html><head>{head}</head><body><p>{said}</p></body></html>".encode(letters)
    web = _web(tmp_path, lambda r: httpx.Response(200, content=page, headers={"content-type": server}))
    assert said in (await web.fetch_page("https://example.org/a"))[0]


async def test_a_page_without_an_end_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            while True:
                await asyncio.sleep(0.01)
                yield b"a"

    monkeypatch.setattr(web_module, "_WHOLE_PAGE_S", 0.2)
    web = _web(tmp_path, lambda r: httpx.Response(200, stream=Drip(), headers={"content-type": "text/plain"}))
    with pytest.raises(ValueError, match="did not come to an end"):
        await web.fetch_page("https://example.org/a")
