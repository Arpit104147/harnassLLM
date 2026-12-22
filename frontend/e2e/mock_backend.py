"""Live local harnassLLM FastAPI daemon backed by a deterministic scripted provider for Playwright E2E tests."""

from __future__ import annotations

import asyncio
import atexit
from collections.abc import AsyncIterator
import json
import os
from pathlib import Path
import shutil
import tempfile

import uvicorn

# Keep sandbox / E2E config cleanly isolated inside /tmp
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="harnass_e2e_"))
atexit.register(lambda: shutil.rmtree(_TMP_ROOT, ignore_errors=True))

_WS = _TMP_ROOT / "workspace"
_WS.mkdir(parents=True, exist_ok=True)
(_WS / "src").mkdir(parents=True, exist_ok=True)
(_WS / "src" / "app.py").write_text(
    "VERSION = 1\n\n\ndef greet(name: str) -> str:\n    return f'hello {name}'\n",
    encoding="utf-8",
)
(_WS / "README.md").write_text("# harnassLLM E2E Workspace\n", encoding="utf-8")

_WS_TWO = _TMP_ROOT / "workspace_two"
_WS_TWO.mkdir(parents=True, exist_ok=True)
(_WS_TWO / "README.md").write_text("# Secondary E2E Workspace\n", encoding="utf-8")

_GLOBAL_CFG = _TMP_ROOT / ".global"
_GLOBAL_CFG.mkdir(parents=True, exist_ok=True)
os.environ["HARNASS_CONFIG_DIR"] = str(_GLOBAL_CFG)

from harnass.config import HarnessConfig, ProviderType  # noqa: E402
from harnass.models import LoadedModelInfo, ModelDialect  # noqa: E402
from harnass.providers.base import (  # noqa: E402
    BaseProviderAdapter,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.providers._streaming import diagnose_provider_error  # noqa: E402
from harnass.server import create_app  # noqa: E402
from harnass.tools import line_hash  # noqa: E402


class _E2EMockAdapter(BaseProviderAdapter):
    """Deterministic multi-model streaming mock provider for browser E2E verification."""

    async def list_models(self) -> list[LoadedModelInfo]:
        return [
            LoadedModelInfo(
                model_id="google/gemma-4-26b-a4b-qat",
                provider=ProviderType.LM_STUDIO,
                context_length=16384,
                max_context_length=131072,
                dialect=ModelDialect.GEMMA4,
                is_loaded=True,
            ),
            LoadedModelInfo(
                model_id="unsloth/inkling-2-mini",
                provider=ProviderType.LM_STUDIO,
                context_length=32768,
                max_context_length=131072,
                dialect=ModelDialect.INKLING_LOOP,
                is_loaded=True,
            ),
        ]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        last_msg = request.messages[-1] if request.messages else {}
        role = str(last_msg.get("role", ""))

        # Handle tool-followup turns inside a single agent loop
        if role == "tool":
            tool_name = str(last_msg.get("name", ""))
            content = str(last_msg.get("content", ""))

            if tool_name == "fs_read":
                anchor = f"1:{line_hash('VERSION = 1')}"
                yield ProviderStreamChunk(
                    thinking_delta="Applying Hashline edit to src/app.py...",
                )
                await asyncio.sleep(0.02)
                yield ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_edit_1",
                            "function": {
                                "name": "fs_edit",
                                "arguments": json.dumps(
                                    {
                                        "path": "src/app.py",
                                        "edits": [
                                            {
                                                "start_anchor": anchor,
                                                "end_anchor": anchor,
                                                "new": "VERSION = 2",
                                            }
                                        ],
                                    }
                                ),
                            },
                        }
                    ],
                    prompt_tokens=220,
                    completion_tokens=24,
                    finish_reason="tool_calls",
                )
                return

            if tool_name == "fs_edit":
                if content.startswith("ERROR:") or "denied" in content.lower():
                    yield ProviderStreamChunk(
                        content_delta=f"Edit cancelled as requested: {content}",
                        prompt_tokens=260,
                        completion_tokens=16,
                        finish_reason="stop",
                    )
                else:
                    yield ProviderStreamChunk(
                        content_delta="Updated `src/app.py` cleanly.\n\n```python\nVERSION = 2\n```",
                        prompt_tokens=260,
                        completion_tokens=20,
                        finish_reason="stop",
                    )
                return

        # Find latest user prompt
        user_text = ""
        for msg in reversed(request.messages):
            if msg.get("role") == "user":
                user_text = str(msg.get("content", ""))
                break

        if "device lost test" in user_text.lower():
            raise ProviderError(
                diagnose_provider_error(
                    "Engine error (500): decode() failed: vk::Device::waitForFences: ErrorDeviceLost"
                )
            )

        if "csharp" in user_text.lower():
            for token in ["Run ```dotnet run``` after this:\n\n", "```c#\n", "int x = 1;\n", "```\n\n## "]:
                yield ProviderStreamChunk(content_delta=token)
                await asyncio.sleep(0.02)
            yield ProviderStreamChunk(content_delta="Next steps", finish_reason="stop")
            return

        if "long answer" in user_text.lower():
            yield ProviderStreamChunk(content_delta="First half", finish_reason="length")
            return

        if "slow stream" in user_text.lower():
            yield ProviderStreamChunk(thinking_delta="Thinking before slow output...")
            for idx in range(30):
                if cancel_event is not None and cancel_event.is_set():
                    return
                await asyncio.sleep(0.15)
                if cancel_event is not None and cancel_event.is_set():
                    return
                yield ProviderStreamChunk(content_delta=f"chunk{idx} ")
            yield ProviderStreamChunk(
                prompt_tokens=140,
                completion_tokens=30,
                finish_reason="stop",
            )
            return

        if "edit app" in user_text.lower():
            yield ProviderStreamChunk(thinking_delta="Reading src/app.py before editing...")
            await asyncio.sleep(0.02)
            yield ProviderStreamChunk(
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_read_1",
                        "function": {
                            "name": "fs_read",
                            "arguments": json.dumps({"path": "src/app.py"}),
                        },
                    }
                ],
                prompt_tokens=160,
                completion_tokens=15,
                finish_reason="tool_calls",
            )
            return

        # Default normal chat response with thinking + markdown + telemetry
        yield ProviderStreamChunk(thinking_delta="Checking workspace structure first.")
        await asyncio.sleep(0.03)
        for token in [
            "## Summary\n\n",
            "Active model is ",
            f"`{request.model_id}`",
            " with healthy workspace.\n\n",
            "```python\nprint('harnassLLM')\n```",
        ]:
            if cancel_event is not None and cancel_event.is_set():
                return
            await asyncio.sleep(0.02)
            yield ProviderStreamChunk(content_delta=token)

        yield ProviderStreamChunk(
            prompt_tokens=320,
            completion_tokens=28,
            finish_reason="stop",
        )


def main() -> None:
    cfg = HarnessConfig(
        workspace_root=_WS,
        global_config_dir=_GLOBAL_CFG,
        auto_index_graph=True,
    )
    app = create_app(
        cfg,
        adapter_overrides={
            ProviderType.LM_STUDIO: _E2EMockAdapter(),
            ProviderType.UNSLOTH_STUDIO: _E2EMockAdapter(),
        },
        auth_token="e2e-secret-token",
    )
    uvicorn.run(app, host="127.0.0.1", port=18765, log_level="warning")


if __name__ == "__main__":
    main()
