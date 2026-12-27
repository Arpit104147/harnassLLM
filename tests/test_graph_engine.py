"""Tests for Phase 3 Graphify zero-token AST pipeline, guards, and graph_query."""

import asyncio
import json
from pathlib import Path

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import estimate_tokens
from harnass.models import LoadedModelInfo, SessionInfo, ToolCall
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import GraphManager, attach_phase2_tools, build_phase2_bundle


def _write_sample_repo(ws: Path) -> None:
    (ws / "auth.py").write_text(
        "def verify_token(token: str) -> bool:\n"
        "    return len(token) > 5\n",
        encoding="utf-8",
    )
    (ws / "service.py").write_text(
        "from auth import verify_token\n\n"
        "def authorize_request(token: str) -> str:\n"
        "    if verify_token(token):\n"
        "        return 'allowed'\n"
        "    return 'denied'\n",
        encoding="utf-8",
    )
    (ws / "api.py").write_text(
        "from service import authorize_request\n\n"
        "def handle_route(token: str) -> str:\n"
        "    return authorize_request(token)\n",
        encoding="utf-8",
    )


async def test_workspace_guard_skips_non_code_blocked_and_oversized_dirs(tmp_path: Path) -> None:
    # 1. Pure docs/assets directory -> skipped_non_code
    docs_dir = tmp_path / "docs_only"
    docs_dir.mkdir()
    (docs_dir / "notes.md").write_text("# My Notes\nNothing coded.\n", encoding="utf-8")
    (docs_dir / "config.json").write_text('{"k": 1}\n', encoding="utf-8")

    gm = GraphManager(HarnessConfig(workspace_root=docs_dir))
    chk, _ = gm.inspect_workspace(docs_dir)
    assert chk.eligible is False
    assert chk.status == "skipped_non_code"
    res = await gm.ensure_graph(docs_dir)
    assert res.ok is False and res.status == "skipped"
    assert not (docs_dir / "graphify-out").exists()

    # 2. System/non-project root `/tmp` -> skipped_blocked_dir
    chk_tmp, _ = gm.inspect_workspace(Path("/tmp"))
    assert chk_tmp.eligible is False
    assert chk_tmp.status == "skipped_blocked_dir"

    # 3. Oversized code directory exceeding configured limit -> skipped_too_large
    big_dir = tmp_path / "big_repo"
    big_dir.mkdir()
    for i in range(4):
        (big_dir / f"m_{i}.py").write_text(f"def fn_{i}():\n    return {i}\n", encoding="utf-8")
    gm_small_cap = GraphManager(HarnessConfig(workspace_root=big_dir, graph_max_code_files=2))
    chk_big, _ = gm_small_cap.inspect_workspace(big_dir)
    assert chk_big.eligible is False
    assert chk_big.status == "skipped_too_large"


async def test_graphify_ast_build_incremental_delete_and_harness_gitignore(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    _write_sample_repo(ws)

    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        graph_refresh_debounce_s=0.0,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    # Scratch python file inside `.harness/` must be excluded by `.harness/.gitignore`
    (layout.scratch_dir / "scratch_probe.py").write_text("def should_not_index():\n    pass\n", encoding="utf-8")

    gm = GraphManager(cfg)
    r1 = await gm.ensure_graph(ws)
    assert r1.ok is True and r1.status == "built"
    assert r1.nodes_count >= 6
    assert (ws / "graphify-out" / "graph.json").exists()

    raw_graph = json.loads((ws / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    source_files = {str(n.get("source_file", "")) for n in raw_graph.get("nodes", [])}
    assert not any("scratch_probe.py" in sf for sf in source_files)

    # Immediate re-check with no file changes returns fresh without rebuild
    r2 = await gm.ensure_graph(ws)
    assert r2.ok is True and r2.status == "fresh"

    # Edit file -> incremental update adds new symbol
    (ws / "service.py").write_text(
        "from auth import verify_token\n\n"
        "def authorize_request(token: str) -> str:\n"
        "    return 'ok' if verify_token(token) else 'no'\n\n"
        "def audit_login(user: str) -> str:\n"
        "    return user.strip()\n",
        encoding="utf-8",
    )
    r3 = await gm.ensure_graph(ws)
    assert r3.ok is True and r3.status == "updated"

    # Delete a file -> graph rebuild removes stale node cleanly
    (ws / "api.py").unlink()
    r4 = await gm.ensure_graph(ws)
    assert r4.ok is True and r4.status == "updated"
    raw_after = json.loads((ws / "graphify-out" / "graph.json").read_text(encoding="utf-8"))
    assert all("api.py" not in str(n.get("source_file", "")) for n in raw_after.get("nodes", []))


async def test_graph_query_all_modes_bounded_tokens_and_loop(tmp_path: Path) -> None:
    ws = tmp_path / "code_ws"
    ws.mkdir()
    _write_sample_repo(ws)

    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    gm = GraphManager(cfg)
    await gm.ensure_graph(ws)

    session = SessionInfo(
        id="s_graph",
        workspace_root=str(ws),
        title="Graph",
        provider=ProviderType.LM_STUDIO,
        active_model_id="google/gemma-4-26b-a4b-qat",
    )

    for mode, extra in (
        ("overview", {}),
        ("stats", {}),
        ("god_nodes", {}),
        ("query", {"target": "verify_token", "depth": 2}),
        ("node", {"target": "authorize_request"}),
        ("neighbors", {"target": "authorize_request", "depth": 1}),
        ("path", {"target": "handle_route -> verify_token"}),
    ):
        res = await gm.graph_query(
            session,
            ToolCall(id=f"g_{mode}", name="graph_query", arguments={"mode": mode, **extra}),
        )
        assert res.ok is True, f"graph_query failed for {mode}: {res.error}"
        assert estimate_tokens(res.output) < 1000
        if mode == "path":
            assert "verify_token" in res.output
            assert "calls" in res.output or "hop" in res.output.lower()
        if mode == "node":
            assert "service.py" in res.output

    # Bad mode rejected cleanly
    bad = await gm.graph_query(
        session, ToolCall(id="g_bad", name="graph_query", arguments={"mode": "unknown"})
    )
    assert bad.ok is False

    # Today's tool has only a query, which says enough
    for query, expected in (
        ("verify_token", "authorize"),
        ("api.py -> auth.py", "Path"),
        (None, "Overview"),
    ):
        res = await gm.graph_query(session, ToolCall(id="m", name="map", arguments={"query": query} if query else {}))
        assert res.ok and expected in res.output, query

    # The whole loop: the map is offered because it exists, and works under its earlier name
    class _GraphModelAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.step = 0
            self.requests: list[ProviderRequest] = []

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            self.step += 1
            if self.step == 1:
                yield ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "gp1",
                            "function": {
                                "name": "graph_query",
                                "arguments": '{"mode":"path","target":"handle_route -> verify_token"}',
                            },
                        }
                    ],
                )
            else:
                yield ProviderStreamChunk(
                    content_delta="Path is handle_route -> authorize_request -> verify_token."
                )

    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    bundle = build_phase2_bundle(cfg, layout, auto_allow_workspace_edits=True)
    await bundle.initialize()
    adapter = _GraphModelAdapter()
    try:
        db_sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        attach_phase2_tools(loop, db_sess, bundle, store)

        events = [
            ev
            async for ev in loop.run_turn(
                session=db_sess,
                user_text="Trace call path from handle_route to verify_token",
            )
        ]
        assert any(e.type == "done" for e in events)
        assert "map" in [t["function"]["name"] for t in adapter.requests[0].tools]
        # Second step payload (system + header + user + assistant + tool) stays tiny < 1000 tok
        assert estimate_tokens(json.dumps(adapter.requests[1].messages)) < 1000
    finally:
        await bundle.close()
        await store.close()


async def test_fastapi_session_auto_graph_and_graph_endpoints(tmp_path: Path) -> None:
    ws = tmp_path / "api_repo"
    ws.mkdir()
    _write_sample_repo(ws)

    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")

    class _DummyAdapter(BaseProviderAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            yield ProviderStreamChunk(content_delta="ok")

    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: _DummyAdapter()})
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            sess = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(ws),
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                    },
                )
            ).json()
            sid = sess["id"]
            assert (ws / "graphify-out" / "graph.json").exists()

            g_resp = (await client.get(f"/sessions/{sid}/graph")).json()
            assert g_resp["build"]["ok"] is True
            assert "Top Hubs" in g_resp["overview"]
            view = g_resp["view"]
            assert view["files"] and {f["path"] for f in view["files"]} >= {p["file"] for p in view["parts"]}

            r_resp = (await client.post(f"/sessions/{sid}/graph/refresh")).json()
            assert r_resp["ok"] is True and r_resp["status"] == "updated"


def test_graph_manager_accepts_string_paths_defensively(tmp_path: Path) -> None:
    ws = tmp_path / "str_repo"
    ws.mkdir()
    _write_sample_repo(ws)
    gm = GraphManager(HarnessConfig(workspace_root=ws))
    chk, _ = gm.inspect_workspace(str(ws))
    assert chk.eligible is True
    gm.invalidate(str(ws))


async def test_the_picture_of_a_project_shows_which_file_uses_which(tmp_path: Path) -> None:
    (tmp_path / "maths.py").write_text("def add(a, b):\n    return a + b\n\n\ndef twice(a):\n    return add(a, a)\n")
    (tmp_path / "shop.py").write_text("from maths import add\n\n\ndef total(a, b):\n    return add(a, b)\n")
    (tmp_path / "alone.py").write_text("def nothing():\n    return None\n")
    manager = GraphManager(HarnessConfig(workspace_root=tmp_path))
    assert manager.map_view(tmp_path).files == []  # not built yet
    assert (await manager.ensure_graph(tmp_path)).ok
    view = manager.map_view(tmp_path)
    assert {f.path: f.parts for f in view.files} == {"maths.py": 2, "shop.py": 1, "alone.py": 1}
    assert [(link.source, link.target) for link in view.links] == [("shop.py", "maths.py")]
    best = view.parts[0]
    assert (best.name, best.file, best.line) == ("add()", "maths.py", 1) and best.used >= 2
    few = manager.map_view(tmp_path, most_files=2)
    assert [f.path for f in few.files] == ["maths.py", "shop.py"] and few.more_files == 1


async def test_the_picture_of_a_web_page_shows_the_scripts_it_loads(tmp_path: Path) -> None:
    """Plain scripts have no imports. Before, they stood there without any arrow, and the page was missing."""
    (tmp_path / "js").mkdir()
    (tmp_path / "index.html").write_text('<script src="js/game.js"></script><script src="js/draw.js"></script><script>start();</script>')
    (tmp_path / "js/game.js").write_text("let speed = 1;\nfunction start() { return speed; }\nfunction unused() {}\n")
    (tmp_path / "js/draw.js").write_text("function draw() { return speed; }\nfunction once() {}\nonce();\n")
    manager = GraphManager(HarnessConfig(workspace_root=tmp_path))
    assert (await manager.ensure_graph(tmp_path)).ok
    view = manager.map_view(tmp_path)
    assert {link.source: [] for link in view.links}.keys() == {"index.html", "js/draw.js"}
    assert {(link.source, link.target) for link in view.links} == {("index.html", "js/game.js"), ("index.html", "js/draw.js"), ("js/draw.js", "js/game.js")}
    used = {part.name: part.used for part in view.parts}
    assert used["start()"] == 1 and used["once()"] == 1 and used["unused()"] == 0
    assert next(f.parts for f in view.files if f.path == "index.html") == 0
