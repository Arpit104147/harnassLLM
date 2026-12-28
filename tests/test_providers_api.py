"""Tests for LM Studio / Unsloth Studio HTTP adapters and FastAPI SSE daemon."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType, ReasoningMode
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.loop import AgentLoop
from harnass.engine.worklog import WorklogManager
from harnass.models import LoadedModelInfo, ModelDialect, StepRecord
from harnass.providers import LMStudioAdapter, ProviderError, ProviderRequest, UnslothStudioAdapter
from harnass.providers._streaming import build_stream_timeout
from harnass.providers.base import BaseProviderAdapter, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout


async def test_lmstudio_v1_and_v0_discovery_and_dual_streaming(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "key": "google/gemma-4-26b-a4b-qat",
                            "type": "llm",
                            "max_context_length": 131072,
                            "loaded_instances": [
                                {
                                    "id": "google/gemma-4-26b-a4b-qat@0",
                                    "config": {"context_length": 65536},
                                }
                            ],
                        }
                    ]
                },
            )
        if req.url.path == "/v1/chat/completions":
            sse = (
                'data: {"choices":[{"delta":{"reasoning":"think","content":""}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"hello"},"finish_reason":"stop"}],"usage":{"prompt_tokens":200,"completion_tokens":5,"completion_tokens_details":{"reasoning_tokens":19}}}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        if req.url.path == "/v1/messages":
            sse = (
                'event: message_start\ndata: {"type":"message_start","message":{"usage":{"input_tokens":190}}}\n\n'
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"hi anthropic"}}\n\n'
                'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":3}}\n\n'
            )
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / ".global",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        lms = LMStudioAdapter(cfg, client=client)
        models = await lms.list_models()
        assert len(models) == 1
        assert models[0].context_length == 65536
        assert models[0].dialect == ModelDialect.GEMMA4
        assert models[0].igpu_warning is not None

        oai_chunks = [
            c
            async for c in lms.stream_chat(
                ProviderRequest(
                    model_id="google/gemma-4-26b-a4b-qat@0",
                    messages=[{"role": "user", "content": "hi"}],
                    use_anthropic_endpoint=False,
                )
            )
        ]
        assert "".join(c.thinking_delta for c in oai_chunks) == "think"
        assert "".join(c.content_delta for c in oai_chunks) == "hello"
        assert oai_chunks[-1].prompt_tokens == 200
        assert oai_chunks[-1].thinking_tokens == 19

        ant_chunks = [
            c
            async for c in lms.stream_chat(
                ProviderRequest(
                    model_id="google/gemma-4-26b-a4b-qat@0",
                    messages=[{"role": "user", "content": "hi"}],
                    use_anthropic_endpoint=True,
                )
            )
        ]
        assert ant_chunks[0].prompt_tokens == 190
        assert "".join(c.content_delta for c in ant_chunks) == "hi anthropic"

    # Also test v0 fallback when /api/v1/models returns 404
    def v0_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/models":
            return httpx.Response(404)
        if req.url.path == "/api/v0/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "IFM/k2-horizon-mova-36b-a4b",
                            "type": "llm",
                            "state": "loaded",
                            "loaded_context_length": 16384,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(v0_handler)) as client:
        lms_v0 = LMStudioAdapter(cfg, client=client)
        models_v0 = await lms_v0.list_models()
        assert models_v0[0].context_length == 16384
        assert models_v0[0].igpu_warning is None
        assert models_v0[0].dialect == ModelDialect.K2_HORIZON


async def test_unsloth_adapter_auth_and_models(tmp_path: Path) -> None:
    seen_auth: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_auth.append(req.headers.get("authorization", ""))
        if req.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "unsloth/inkling-2-mini", "context_length": 24576}]},
            )
        return httpx.Response(404)

    cfg = HarnessConfig(workspace_root=tmp_path, unsloth_api_key="sk-unsloth-test123")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        unsloth = UnslothStudioAdapter(cfg, client=client)
        models = await unsloth.list_models()
        assert models[0].model_id == "unsloth/inkling-2-mini"
        assert models[0].dialect == ModelDialect.INKLING_LOOP
        assert models[0].context_length == 24576
        assert seen_auth[0] == "Bearer sk-unsloth-test123"


async def test_unsloth_url_v1_normalization_and_401_message(tmp_path: Path) -> None:
    import json
    import pytest
    from harnass.providers.base import ProviderError, ProviderRequest

    seen_requests: list[tuple[str, str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (
                req.url.path,
                req.headers.get("authorization", ""),
                req.headers.get("x-api-key", ""),
            )
        )
        if req.url.path == "/v1/models":
            if req.headers.get("authorization") != "Bearer sk-unsloth-valid":
                return httpx.Response(
                    401,
                    json={
                        "error": {
                            "message": "Not authenticated",
                            "type": "authentication_error",
                            "param": None,
                            "code": None,
                        }
                    },
                )
            return httpx.Response(
                200,
                json={"data": [{"id": "Inkling-2-Mini-GGUF:UD-Q4_K_XL", "max_context_length": 150528}]},
            )
        if req.url.path == "/v1/chat/completions":
            payload = (
                "data: "
                + json.dumps({"choices": [{"delta": {"content": "hello"}, "finish_reason": "stop"}]})
                + "\n\ndata: [DONE]\n\n"
            )
            return httpx.Response(200, text=payload, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    cfg_no_key = HarnessConfig(workspace_root=tmp_path, unsloth_url="http://127.0.0.1:8888/v1/", unsloth_api_key="")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        unsloth = UnslothStudioAdapter(cfg_no_key, client=client)
        assert unsloth.base_url == "http://127.0.0.1:8888"
        with pytest.raises(ProviderError) as exc_info:
            await unsloth.list_models()
        assert "sk-unsloth-" in str(exc_info.value)
        assert "Not authenticated" in str(exc_info.value)

    cfg_with_key = HarnessConfig(
        workspace_root=tmp_path,
        unsloth_url="http://127.0.0.1:8888/v1",
        unsloth_api_key="sk-unsloth-valid",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        unsloth = UnslothStudioAdapter(cfg_with_key, client=client)
        models = await unsloth.list_models()
        assert models[0].model_id == "Inkling-2-Mini-GGUF:UD-Q4_K_XL"
        assert models[0].context_length == 150528
        events = []
        async for ev in unsloth.stream_chat(
            ProviderRequest(
                model_id="Inkling-2-Mini-GGUF:UD-Q4_K_XL",
                messages=[{"role": "user", "content": "hi"}],
            )
        ):
            events.append(ev)
        assert any(ev.content_delta == "hello" for ev in events)

    assert all(not path.startswith("/v1/v1") for path, _, _ in seen_requests)
    assert ("/v1/models", "Bearer sk-unsloth-valid", "sk-unsloth-valid") in seen_requests
    assert ("/v1/chat/completions", "Bearer sk-unsloth-valid", "sk-unsloth-valid") in seen_requests


async def test_unsloth_loaded_flags_alias_ctx_enrichment_and_oom_diagnosis(tmp_path: Path) -> None:
    from harnass.providers._streaming import diagnose_provider_error

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "unsloth/Qwen4-35B-A3B-GGUF",
                            "loaded": False,
                            "status": {"value": "unloaded"},
                        },
                        {
                            "id": "unsloth/Inkling-2-Mini-GGUF",
                            "loaded": True,
                            "display_name": "Inkling-2-Mini-GGUF",
                            "status": {"value": "loaded"},
                        },
                        {
                            "id": "Inkling-2-Mini-GGUF",
                            "loaded": True,
                            "context_length": 150528,
                            "max_context_length": 1048576,
                            "status": {"value": "loaded"},
                        },
                    ]
                },
            )
        return httpx.Response(404)

    cfg = HarnessConfig(workspace_root=tmp_path, unsloth_api_key="sk-unsloth-valid")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        unsloth = UnslothStudioAdapter(cfg, client=client)
        models = await unsloth.list_models()

    by_id = {m.model_id: m for m in models}
    assert models[0].model_id == "Inkling-2-Mini-GGUF"
    assert by_id["Inkling-2-Mini-GGUF"].is_loaded is True
    assert by_id["Inkling-2-Mini-GGUF"].context_length == 150528
    assert by_id["Inkling-2-Mini-GGUF"].max_context_length == 1048576
    assert by_id["Inkling-2-Mini-GGUF"].reasoning_ui_mode == "slider"
    assert by_id["Inkling-2-Mini-GGUF"].reasoning_levels == ["off", "low", "medium", "high", "xhigh", "max"]
    assert by_id["unsloth/Inkling-2-Mini-GGUF"].is_loaded is True
    assert by_id["unsloth/Inkling-2-Mini-GGUF"].context_length == 150528
    assert by_id["unsloth/Qwen4-35B-A3B-GGUF"].is_loaded is False

    oom_diag = diagnose_provider_error("vk::Device::allocateMemory: ErrorOutOfDeviceMemory")
    assert "memory ran out" in oom_diag and "context length" in oom_diag
    crash_diag = diagnose_provider_error(
        "Lost connection to the model server. It may have crashed -- try reloading the model."
    )
    assert "one answer at a time" in crash_diag
    auth_diag = diagnose_provider_error('HTTP 401: {"error":{"message":"Not authenticated"}}')
    assert "sk-unsloth-" in auth_diag


class _FakeDaemonAdapter(BaseProviderAdapter):
    async def list_models(self) -> list[LoadedModelInfo]:
        return [
            LoadedModelInfo(
                model_id="google/gemma-4-26b-a4b-qat",
                provider=ProviderType.LM_STUDIO,
                context_length=16384,
                dialect=ModelDialectRegistry.detect("google/gemma-4-26b-a4b-qat"),
                is_loaded=True,
            )
        ]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        yield ProviderStreamChunk(
            content_delta="Daemon reply ok.",
            prompt_tokens=260,
            completion_tokens=4,
        )


async def test_fastapi_daemon_endpoints_and_sse_stream(tmp_path: Path) -> None:
    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / ".global",
    )
    app = create_app(
        cfg,
        adapter_overrides={ProviderType.LM_STUDIO: _FakeDaemonAdapter()},
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            health = await client.get("/health")
            assert health.json()["status"] == "ok"

            models = (await client.get("/models?provider=lmstudio")).json()
            assert models[0]["model_id"] == "google/gemma-4-26b-a4b-qat"

            preflight = (
                await client.post(
                    "/preflight",
                    json={"provider": "lmstudio", "model_id": "google/gemma-4-26b-a4b-qat"},
                )
            ).json()
            assert preflight["ok"] is True
            assert preflight["loaded_context_length"] == 16384

            sess = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(tmp_path),
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                        "reasoning_mode": ReasoningMode.FAST.value,
                    },
                )
            ).json()
            sid = sess["id"]

            async with client.stream(
                "POST", f"/sessions/{sid}/chat", json={"message": "Hello daemon"}
            ) as resp:
                assert resp.status_code == 200
                raw_sse = (await resp.aread()).decode("utf-8")
            assert "event: content_delta" in raw_sse
            assert "Daemon reply ok." in raw_sse
            assert "event: telemetry" in raw_sse
            assert "event: done" in raw_sse

            worklog_data = (await client.get(f"/sessions/{sid}/worklog")).json()
            assert worklog_data["session_id"] == sid
            assert "Steps of this session" in worklog_data["worklog"]


async def test_lmstudio_api_capabilities_and_load_model(tmp_path: Path) -> None:
    loaded = False
    load_payloads: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal loaded
        if req.url.path == "/api/v1/models":
            instances = (
                [{"id": "ifm/k2-horizon-mova-36b-a4b", "config": {"context_length": 24576}}]
                if loaded
                else []
            )
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "key": "ifm/k2-horizon-mova-36b-a4b",
                            "type": "llm",
                            "quantization": {"size_bytes": 24_051_816_857},
                            "capabilities": {
                                "reasoning": {
                                    "allowed_options": ["low", "medium", "high"],
                                    "default": "low",
                                }
                            },
                            "loaded_instances": instances,
                        }
                    ]
                },
            )
        if req.url.path == "/api/v1/models/load":
            load_payloads.append(json.loads(req.content.decode("utf-8")))
            loaded = True
            return httpx.Response(200, json={"status": "loaded"})
        return httpx.Response(404)

    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / ".global",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        lms = LMStudioAdapter(cfg, client=http_client)
        app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: lms})
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                listed = (await client.get("/models?provider=lmstudio")).json()
                assert len(listed) == 1
                assert listed[0]["is_loaded"] is False
                assert listed[0]["capability_source"] == "api"
                assert listed[0]["reasoning_levels"] == ["low", "medium", "high"]
                assert listed[0]["approx_ram_gb"] == 22.4

                reloaded = (
                    await client.post(
                        "/models/load",
                        json={
                            "provider": "lmstudio",
                            "model_id": "ifm/k2-horizon-mova-36b-a4b",
                            "context_length": 24576,
                        },
                    )
                ).json()
                assert len(load_payloads) == 1
                assert load_payloads[0]["flash_attention"] is True
                assert reloaded[0]["is_loaded"] is True
                assert reloaded[0]["context_length"] == 24576


async def test_stream_raises_on_midstream_sse_error_and_empty_stream(tmp_path: Path) -> None:
    def err_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/chat/completions":
            sse = (
                'data: {"error":{"code":500,"message":"decode() failed: vk::Device::waitForFences: ErrorDeviceLost","type":"server_error"}}\n\n'
            )
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / ".global",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as client:
        lms = LMStudioAdapter(cfg, client=client)
        with pytest.raises(ProviderError, match="graphics chip stopped working.*ErrorDeviceLost"):
            async for _ in lms.stream_chat(
                ProviderRequest(
                    model_id="unsloth/inkling-2-mini",
                    messages=[{"role": "user", "content": "hi"}],
                )
            ):
                pass

    class _EmptyStreamAdapter(BaseProviderAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            if False:
                yield ProviderStreamChunk()

    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    try:
        sess = await store.create_session(
            workspace_root=tmp_path,
            provider=ProviderType.LM_STUDIO,
            active_model_id="unsloth/inkling-2-mini",
        )
        loop = AgentLoop(
            config=cfg, layout=layout, store=store, adapter=_EmptyStreamAdapter()
        )
        events = [
            ev async for ev in loop.run_turn(session=sess, user_text="test empty stream")
        ]
        err_evs = [ev for ev in events if ev.type == "error"]
        assert len(err_evs) == 1
        assert "empty answer" in err_evs[0].data["message"].lower()
        assert not any(ev.type == "done" for ev in events)
    finally:
        await store.close()


async def test_streaming_unlimited_read_timeout_readtimeout_diagnosis_and_sse_keepalive(
    tmp_path: Path,
) -> None:
    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / ".global",
    )
    assert cfg.stream_read_timeout_s is None
    default_timeout = build_stream_timeout(cfg.stream_read_timeout_s)
    assert default_timeout.connect == 15.0
    assert default_timeout.read is None

    def timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        lms = LMStudioAdapter(cfg, client=client)
        with pytest.raises(ProviderError) as exc_info:
            async for _ in lms.stream_chat(
                ProviderRequest(
                    model_id="unsloth/inkling-2-mini",
                    messages=[{"role": "user", "content": "hi"}],
                )
            ):
                pass
        msg = str(exc_info.value)
        assert "Engine stream interrupted (ReadTimeout) — " in msg
        assert "ReadTimeout):" not in msg
        assert "heavy CPU or large-prompt prefill" in msg

    class _SlowPrefillAdapter(BaseProviderAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return [
                LoadedModelInfo(
                    model_id="unsloth/inkling-2-mini",
                    provider=ProviderType.LM_STUDIO,
                    is_loaded=True,
                )
            ]

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            await asyncio.sleep(0.06)
            yield ProviderStreamChunk(content_delta="prefill done", finish_reason="stop")

    app = create_app(
        cfg,
        adapter_overrides={ProviderType.LM_STUDIO: _SlowPrefillAdapter()},
        sse_keepalive_s=0.015,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as api:
            sess_resp = await api.post(
                "/sessions",
                json={
                    "provider": "lmstudio",
                    "active_model_id": "unsloth/inkling-2-mini",
                    "workspace_root": str(tmp_path),
                    "chat_only": True,
                },
            )
            assert sess_resp.status_code == 200
            sid = sess_resp.json()["id"]
            async with api.stream(
                "POST",
                f"/sessions/{sid}/chat",
                json={"message": "hi"},
            ) as resp:
                raw_sse = (await resp.aread()).decode("utf-8")
            assert ": keepalive\n\n" in raw_sse
            assert "event: content_delta" in raw_sse
            assert "prefill done" in raw_sse
            assert "event: done" in raw_sse


async def test_lmstudio_enrichment_v1_fallback_context_and_load_diagnosis(tmp_path: Path) -> None:
    def fallback_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path in ("/api/v1/models", "/api/v0/models"):
            return httpx.Response(404)
        if req.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "unsloth/inkling-2-mini",
                            "max_model_len": 65536,
                            "max_context_length": 131072,
                        }
                    ]
                },
            )
        if req.url.path == "/api/v1/models/load":
            return httpx.Response(
                500,
                json={"error": {"message": "vk::Device::allocateMemory: ErrorOutOfDeviceMemory"}},
            )
        return httpx.Response(404)

    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global")
    async with httpx.AsyncClient(transport=httpx.MockTransport(fallback_handler)) as client:
        lms = LMStudioAdapter(cfg, client=client)
        models = await lms.list_models()
        assert len(models) == 1
        assert models[0].context_length == 65536
        assert models[0].igpu_warning is not None
        assert models[0].reasoning_ui_mode == "slider"
        assert "max" in models[0].reasoning_levels

        with pytest.raises(ProviderError, match="memory ran out"):
            await lms.load_model("unsloth/inkling-2-mini", 65536)


def test_openai_payload_includes_cache_prompt_and_max_tokens() -> None:
    from harnass.providers._streaming import build_openai_payload

    payload = build_openai_payload(
        ProviderRequest(
            model_id="unsloth/inkling-2-mini",
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=3072,
            cache_prompt=True,
        )
    )
    assert payload["cache_prompt"] is True
    assert payload["max_tokens"] == 3072

    payload_no_cache = build_openai_payload(
        ProviderRequest(
            model_id="unsloth/inkling-2-mini",
            messages=[{"role": "user", "content": "hi"}],
            cache_prompt=False,
        )
    )
    assert "cache_prompt" not in payload_no_cache


def test_notes_use_plain_words_and_a_short_path(tmp_path: Path) -> None:
    (tmp_path / "ws").mkdir()
    layout = WorkspaceLayout(tmp_path / "ws", tmp_path / ".global")
    paths = layout.session_paths("s_notes")
    step = StepRecord(
        step_number=1, model_id="m", intent="read the file", action="read", target="a.py",
        status="ERROR", mistake_diagnosis="wrong name", error_snippet="No such file",
    )
    WorklogManager.append_step(paths.worklog_path, layout.handoff_path, step)
    worklog = paths.worklog_path.read_text(encoding="utf-8")
    handoff = layout.handoff_path.read_text(encoding="utf-8")
    assert worklog.startswith("# Steps of this session")
    assert "- **What went wrong:** wrong name" in worklog
    assert "`.harness/sessions/s_notes/WORKLOG.md`" in handoff and str(tmp_path) not in handoff
    for jargon in ("Handoff", "Worklog", "Diagnosis", "diagnosis", "Blockers", "Intent"):
        assert jargon not in worklog + handoff.replace("WORKLOG.md", "")
