"""Tests for Phase 5.1 sidecar bearer auth, ephemeral port handshake, and typed UI endpoints."""

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import WorkspaceLayout


class _FakeUiAdapter(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="google/gemma-4-26b-a4b-qat", context_length=16384)]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta="ok")


async def test_bearer_auth_settings_workspace_files_and_drawer_endpoints(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "src").mkdir()
    (ws / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (ws / "README.md").write_text("# Doc\n", encoding="utf-8")

    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        lmstudio_api_key="sk-secret-local-9876",
        auto_index_graph=False,
    )
    fake_adapter = _FakeUiAdapter()
    app = create_app(
        cfg,
        adapter_overrides={ProviderType.LM_STUDIO: fake_adapter},
        auth_token="tok-51-secret",
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1. /health allows unauthenticated ping and advertises auth_required=True
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.json()["auth_required"] is True

            # 2. Protected routes reject missing or wrong Bearer token
            assert (await client.get("/sessions")).status_code == 401
            assert (
                await client.get("/sessions", headers={"Authorization": "Bearer wrong"})
            ).status_code == 401

            headers = {"Authorization": "Bearer tok-51-secret"}
            assert (await client.get("/sessions", headers=headers)).status_code == 200

            # 3. Settings GET/PATCH masks key preview and persists settings.json
            st = (await client.get("/settings", headers=headers)).json()
            assert st["lmstudio_api_key_preview"] == "sk-s...9876"
            assert "sk-secret-local-9876" not in json.dumps(st)

            updated = (
                await client.patch(
                    "/settings",
                    headers=headers,
                    json={
                        "soft_token_cap": 8500,
                        "lmstudio_url": "http://127.0.0.1:1235",
                        "fs_read_line_cap": 120,
                        "web_line_cap": 90,
                    },
                )
            ).json()
            assert updated["soft_token_cap"] == 8500
            assert updated["lmstudio_url"] == "http://127.0.0.1:1235"
            assert updated["fs_read_line_cap"] == 120
            assert updated["web_line_cap"] == 90
            assert Path(updated["settings_path"]).exists()

            # 4. @file autocomplete workspace scanner (and 5s TTL cache reuses scan cleanly)
            files_resp = (
                await client.get("/workspace/files", headers=headers, params={"q": "main"})
            ).json()
            assert files_resp["files"] == ["src/main.py"]
            doc_resp = (
                await client.get("/workspace/files", headers=headers, params={"q": "readme"})
            ).json()
            assert doc_resp["files"] == ["README.md"]

            # 5. Direct drawer PTY exec + scratch list/read
            sess = (
                await client.post(
                    "/sessions",
                    headers=headers,
                    json={
                        "workspace_root": str(ws),
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                        "terminal_mode": TerminalMode.BASIC.value,
                    },
                )
            ).json()
            sid = sess["id"]

            term = (
                await client.post(
                    f"/sessions/{sid}/terminal/exec",
                    headers=headers,
                    json={"command": "ls"},
                )
            ).json()
            assert term["ok"] is True
            assert "README.md" in term["output"]

            scratch_file = ws / ".harness" / "scratch" / "cmd_999.log"
            scratch_file.write_text("line1\nline2\nline3\n", encoding="utf-8")
            sc_list = (await client.get(f"/sessions/{sid}/scratch", headers=headers)).json()
            assert any(f["name"] == "cmd_999.log" for f in sc_list["files"])

            sc_slice = (
                await client.get(
                    f"/sessions/{sid}/scratch/read",
                    headers=headers,
                    params={"name": "cmd_999.log", "start_line": 2},
                )
            ).json()
            assert sc_slice["content"] == "line2\nline3"

            # Archived messages open in full, not only the part a model gets at once
            archive = WorkspaceLayout(ws, cfg.global_config_dir).session_paths(sid).archive_dir
            (archive / "chunk_009.md").write_text("\n".join(f"line {i}" for i in range(1, 401)))
            opened = await client.get(
                f"/sessions/{sid}/archives/read", headers=headers, params={"chunk_name": "chunk_009.md"}
            )
            assert opened.json()["content"].endswith("line 400")

            # 6. Chat-only session flag persists and toggles cleanly via PATCH
            chat_sess = (
                await client.post(
                    "/sessions",
                    headers=headers,
                    json={
                        "workspace_root": str(ws),
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                        "chat_only": True,
                    },
                )
            ).json()
            assert chat_sess["chat_only"] is True
            toggled = (
                await client.patch(
                    f"/sessions/{chat_sess['id']}",
                    headers=headers,
                    json={"chat_only": False},
                )
            ).json()
            assert toggled["chat_only"] is False

            # 7. Per-project Agent Rules & Project Brief endpoints isolate across workspaces and inject into Slot 3
            ws_other = tmp_path / "other_repo"
            ws_other.mkdir()
            saved_a = (
                await client.put(
                    "/workspace/prompts",
                    headers=headers,
                    json={
                        "workspace_root": str(ws),
                        "project_rules": "Run pytest after every edit.",
                        "project_brief": "Payment service repo; be extra careful.",
                    },
                )
            ).json()
            assert saved_a["project_rules"] == "Run pytest after every edit."
            assert saved_a["project_brief"] == "Payment service repo; be extra careful."
            assert saved_a["estimated_tokens"] > 0
            assert Path(saved_a["rules_path"]).exists()
            assert Path(saved_a["brief_path"]).exists()

            other_prompts = (
                await client.get(
                    "/workspace/prompts",
                    headers=headers,
                    params={"workspace_root": str(ws_other)},
                )
            ).json()
            assert other_prompts["project_rules"] == ""
            assert other_prompts["project_brief"] == ""
            assert other_prompts["estimated_tokens"] == 0

            async with client.stream(
                "POST",
                f"/sessions/{sid}/chat",
                headers=headers,
                json={"message": "Inspect main.py"},
            ) as resp:
                assert resp.status_code == 200
                await resp.aread()
            slot3 = fake_adapter.requests[-1].messages[0]["content"]
            assert "[PROJECT BRIEF]\nPayment service repo; be extra careful." in slot3
            assert "[PROJECT RULES — MUST FOLLOW]\nRun pytest after every edit." in slot3
            refreshed = (await client.get(f"/sessions/{sid}", headers=headers)).json()
            assert refreshed["title"] == "Inspect main.py"


async def test_terminal_tab_runs_what_the_user_types_but_keeps_the_blocks(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".g", auto_index_graph=False)
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            body = {"workspace_root": str(ws), "active_model_id": "m"}
            sid = (await client.post("/sessions", json=body)).json()["id"]

            async def run(command: str) -> dict:
                url = f"/sessions/{sid}/terminal/exec"
                return (await client.post(url, json={"command": command})).json()

            assert (await run("mkdir made && echo done"))["ok"] is True
            assert (ws / "made").is_dir()
            # Only harmless commands belong here: this test uses the real terminal
            assert (await run("printenv"))["ok"] is False


async def test_the_page_can_read_why_it_was_refused(tmp_path: Path) -> None:
    """Without these headers the browser hides the answer, and the page thinks no server is running."""
    app = create_app(HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g"), auth_token="right")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            page = "http://127.0.0.1:5173"
            for password in ({}, {"Authorization": "Bearer wrong"}):
                refused = await client.get("/sessions", headers={"Origin": page, **password})
                assert refused.status_code == 401
                assert refused.headers.get("access-control-allow-origin") == page
            stranger = await client.get("/sessions", headers={"Origin": "http://evil.example"})
            assert stranger.status_code == 401 and "access-control-allow-origin" not in stranger.headers


async def test_requests_for_other_host_names_are_refused(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g")
    app = create_app(cfg, allowed_hosts=frozenset({"127.0.0.1", "localhost", "::1"}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
        ) as client:
            for host in ("127.0.0.1:8765", "localhost", "[::1]:8765"):
                assert (await client.get("/sessions", headers={"Host": host})).status_code == 200
            for host in ("evil.example", "127.0.0.1.evil.example", ""):
                assert (await client.get("/sessions", headers={"Host": host})).status_code == 403


async def test_settings_reject_unusable_numbers_and_keep_unknown_keys(tmp_path: Path) -> None:
    folder = tmp_path / ".g"
    folder.mkdir()
    (folder / "settings.json").write_text('{"my_own_key": 1, "max_steps_per_turn": 20}')
    cfg = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=folder)
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for bad in ({"soft_token_cap": 0}, {"soft_token_cap": -5}, {"max_output_tokens": 1}):
                assert (await client.patch("/settings", json=bad)).status_code == 422
            saved = await client.patch("/settings", json={"max_output_tokens": 8000})
            assert saved.json()["max_output_tokens"] == 8000
    on_disk = json.loads((folder / "settings.json").read_text())
    assert on_disk["my_own_key"] == 1 and on_disk["max_steps_per_turn"] == 20
    assert (folder / "settings.json").stat().st_mode & 0o777 == 0o600


async def test_cli_serve_ephemeral_port_ready_json_handshake(tmp_path: Path) -> None:
    ws = tmp_path / "srv_ws"
    ws.mkdir()
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "harnass.cli",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--workspace",
        str(ws),
        "--auth-token",
        "ephem-tok-42",
        "--print-ready-json",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "HOME": str(tmp_path)},
    )
    try:
        assert proc.stdout is not None
        raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=10.0)
        info = json.loads(raw_line.decode("utf-8"))
        assert info["event"] == "harnassllm_ready"
        assert info["port"] > 0
        assert info["auth_required"] is True

        # Verify actual HTTP roundtrip against ephemeral sidecar port with Bearer auth
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{info['port']}") as client:
            health = await client.get("/health")
            assert health.status_code == 200 and health.json()["auth_required"] is True
            unauth = await client.get("/sessions")
            assert unauth.status_code == 401
            authed = await client.get(
                "/sessions", headers={"Authorization": "Bearer ephem-tok-42"}
            )
            assert authed.status_code == 200
    finally:
        if proc.returncode is None:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=5.0)


async def test_workspace_isolation_session_deletion_and_registry(tmp_path: Path) -> None:
    ws_one = tmp_path / "repo_one"
    ws_two = tmp_path / "repo_two"
    ws_three = tmp_path / "repo_three"
    ws_one.mkdir()
    ws_two.mkdir()
    ws_three.mkdir()

    cfg = HarnessConfig(
        workspace_root=ws_one,
        global_config_dir=tmp_path / ".global",
        auto_index_graph=False,
    )
    app = create_app(
        cfg,
        adapter_overrides={ProviderType.LM_STUDIO: _FakeUiAdapter()},
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1. Missing workspace directory returns 404
            bad_ws = await client.post(
                "/workspaces", json={"workspace_root": str(tmp_path / "missing_dir")}
            )
            assert bad_ws.status_code == 404

            # 2. Register workspace_two and workspace_three even with zero chats
            reg2 = await client.post("/workspaces", json={"workspace_root": str(ws_two)})
            assert reg2.status_code == 200
            reg3 = await client.post("/workspaces", json={"workspace_root": str(ws_three)})
            assert reg3.status_code == 200
            listed_ws = reg3.json()["workspaces"]
            assert str(ws_one.resolve()) in listed_ws
            assert str(ws_two.resolve()) in listed_ws
            assert str(ws_three.resolve()) in listed_ws

            # Remove ws_three cleanly
            del_ws = await client.delete(
                "/workspaces", params={"workspace_root": str(ws_three)}
            )
            assert del_ws.status_code == 200
            assert str(ws_three.resolve()) not in del_ws.json()["workspaces"]

            # 3. Create sessions in ws_one and ws_two and verify strict isolation filter
            s1 = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(ws_one),
                        "title": "Alpha One",
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                    },
                )
            ).json()
            s2 = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(ws_two),
                        "title": "Beta Two",
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                    },
                )
            ).json()

            # Chat inside s2 so disk transcript/session files exist
            async with client.stream(
                "POST", f"/sessions/{s2['id']}/chat", json={"message": "hello"}
            ) as resp:
                assert resp.status_code == 200
                await resp.aread()
            assert (ws_two / ".harness" / "sessions" / s2["id"]).exists()

            only_one = (
                await client.get("/sessions", params={"workspace_root": str(ws_one)})
            ).json()
            only_two = (
                await client.get("/sessions", params={"workspace_root": str(ws_two)})
            ).json()
            assert [s["id"] for s in only_one] == [s1["id"]]
            assert [s["id"] for s in only_two] == [s2["id"]]

            # 4. Delete session s2 cleans SQLite rows, disk dir, and subsequent GET returns 404
            deleted = await client.delete(f"/sessions/{s2['id']}")
            assert deleted.status_code == 200
            assert deleted.json()["deleted"] is True
            assert deleted.json()["id"] == s2["id"]
            assert not (ws_two / ".harness" / "sessions" / s2["id"]).exists()
            assert (await client.get(f"/sessions/{s2['id']}")).status_code == 404
            assert (await client.delete(f"/sessions/{s2['id']}")).status_code == 404
            assert (
                await client.get("/sessions", params={"workspace_root": str(ws_two)})
            ).json() == []

            # 5. Deleting a workspace WITH existing sessions cascades chat cleanup while keeping source files
            keep_file = ws_two / "keep_me.py"
            keep_file.write_text("KEEP = True\n", encoding="utf-8")
            s2_extra = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(ws_two),
                        "title": "Workspace Purge Test",
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                    },
                )
            ).json()
            assert (ws_two / ".harness" / "sessions" / s2_extra["id"]).exists()
            purged = await client.delete(
                "/workspaces", params={"workspace_root": str(ws_two)}
            )
            assert purged.status_code == 200
            assert str(ws_two.resolve()) not in purged.json()["workspaces"]
            assert (await client.get(f"/sessions/{s2_extra['id']}")).status_code == 404
            assert not (ws_two / ".harness" / "sessions" / s2_extra["id"]).exists()
            assert keep_file.read_text(encoding="utf-8") == "KEEP = True\n"
