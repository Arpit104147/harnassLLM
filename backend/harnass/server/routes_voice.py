"""Routes for Voice Mode asset management and bidirectional low-latency `/ws/voice`."""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.engine.voice_chunker import VoiceClauseChunker
from harnass.runtime import voice_assets
from harnass.runtime.voice_worker import STATUS_CUE_TEXTS, cpu_thread_budget, detect_linux_recorder, pcm16_rms, synthesize_chime_pcm16


class InstallVoiceRequest(BaseModel):
    preset: voice_assets.VoicePreset = "fast"


class VoiceTestRequest(BaseModel):
    text: str = Field(default="Voice mode is ready on your computer.", min_length=1, max_length=240)


class VoiceTestResponse(BaseModel):
    ok: bool
    installed: bool
    threads: int
    linux_recorder: bool
    message: str


class VoiceInstallState:
    """Tracks background voice download progress so UI polls cleanly."""

    def __init__(self) -> None:
        self.downloading = False
        self.progress = 0.0
        self.label = ""
        self.error = ""
        self.task: asyncio.Task[None] | None = None


def build_voice_router(cfg: HarnessConfig, auth_token: str = "") -> APIRouter:
    router = APIRouter()
    state = VoiceInstallState()

    def _status() -> voice_assets.VoiceStatus:
        return voice_assets.get_voice_status(
            cfg,
            downloading=state.downloading,
            progress=state.progress,
            progress_label=state.label,
            error=state.error,
        )

    @router.get("/voice/status", response_model=voice_assets.VoiceStatus)
    async def voice_status() -> voice_assets.VoiceStatus:
        return _status()

    @router.post("/voice/install", response_model=voice_assets.VoiceStatus)
    async def voice_install(body: InstallVoiceRequest) -> voice_assets.VoiceStatus:
        if state.downloading:
            return _status()
        cfg.voice_preset = body.preset
        cfg.save_user_settings()
        state.downloading = True
        state.progress = 0.02
        state.label = "Preparing download…"
        state.error = ""

        def _on_progress(frac: float, label: str) -> None:
            state.progress = frac
            state.label = label

        async def _run() -> None:
            try:
                await voice_assets.install_preset(cfg, body.preset, on_progress=_on_progress)
                state.progress = 1.0
                state.label = "Voice engine ready."
            except Exception as exc:
                state.error = str(exc)
                state.label = "Download failed."
            finally:
                state.downloading = False

        state.task = asyncio.create_task(_run())
        return _status()

    @router.delete("/voice/uninstall", response_model=voice_assets.VoiceStatus)
    async def voice_uninstall() -> voice_assets.VoiceStatus:
        if state.task and not state.task.done():
            state.task.cancel()
        state.downloading = False
        state.progress = 0.0
        state.label = ""
        state.error = ""
        return voice_assets.uninstall_voice(cfg)

    @router.post("/voice/test", response_model=VoiceTestResponse)
    async def voice_test(body: VoiceTestRequest) -> VoiceTestResponse:
        st = _status()
        rec = detect_linux_recorder() is not None
        threads = cpu_thread_budget()
        if not st.installed:
            return VoiceTestResponse(
                ok=True,
                installed=False,
                threads=threads,
                linux_recorder=rec,
                message="Voice engine not downloaded yet; browser WebSpeech fallback / chime ready.",
            )
        return VoiceTestResponse(
            ok=True,
            installed=True,
            threads=threads,
            linux_recorder=rec,
            message=f"Ready ({st.active_preset} preset, {threads} CPU threads): {body.text[:60]}",
        )

    @router.websocket("/ws/voice")
    async def voice_ws(ws: WebSocket) -> None:
        if auth_token:
            supplied = ws.query_params.get("token", "")
            if not supplied:
                hdr = ws.headers.get("authorization", "")
                if hdr.startswith("Bearer "):
                    supplied = hdr[7:].strip()
            if not supplied or not secrets.compare_digest(supplied, auth_token):
                await ws.close(code=4401)
                return

        await ws.accept()
        chunker = VoiceClauseChunker()
        chime_b64 = base64.b64encode(synthesize_chime_pcm16()).decode("ascii")
        speech_active = False
        silence_ms = 0
        speech_ms = 0
        cancelled_gen = 0

        await ws.send_json(
            {
                "type": "ready",
                "installed": _status().installed,
                "preset": cfg.voice_preset,
                "threads": cpu_thread_budget(),
                "silence_ms": cfg.voice_silence_ms,
                "chime_pcm_b64": chime_b64,
                "cue_texts": STATUS_CUE_TEXTS,
            }
        )

        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if raw_bytes := msg.get("bytes"):
                    rms = pcm16_rms(raw_bytes)
                    frame_ms = max(10, int(len(raw_bytes) / 32))  # 16kHz * 2 bytes = 32 bytes/ms
                    if rms >= 0.02:
                        if not speech_active:
                            speech_active = True
                            cancelled_gen += 1
                            await ws.send_json({"type": "speech_start", "gen": cancelled_gen})
                        speech_ms += frame_ms
                        silence_ms = 0
                    elif speech_active:
                        silence_ms += frame_ms
                        if silence_ms >= cfg.voice_silence_ms:
                            speech_active = False
                            if speech_ms >= 180:
                                await ws.send_json(
                                    {
                                        "type": "speech_end",
                                        "duration_ms": speech_ms,
                                        "chime_pcm_b64": chime_b64,
                                    }
                                )
                            speech_ms = 0
                            silence_ms = 0
                    continue

                if raw_text := msg.get("text"):
                    try:
                        data = json.loads(raw_text)
                    except ValueError:
                        continue
                    kind = data.get("type")
                    if kind == "barge_in":
                        cancelled_gen += 1
                        chunker.reset()
                        await ws.send_json({"type": "cancelled", "gen": cancelled_gen})
                    elif kind == "llm_delta":
                        delta = str(data.get("text") or "")
                        gen = int(data.get("gen") or cancelled_gen)
                        if gen < cancelled_gen:
                            continue
                        for clause in chunker.feed(delta):
                            await ws.send_json({"type": "speak_clause", "text": clause, "gen": gen})
                    elif kind == "llm_end":
                        gen = int(data.get("gen") or cancelled_gen)
                        if gen >= cancelled_gen:
                            for clause in chunker.flush():
                                await ws.send_json({"type": "speak_clause", "text": clause, "gen": gen})
                        await ws.send_json({"type": "turn_done", "gen": gen})
                    elif kind == "cue":
                        cue_key = str(data.get("key") or "thinking")
                        await ws.send_json(
                            {
                                "type": "cue",
                                "key": cue_key,
                                "text": STATUS_CUE_TEXTS.get(cue_key, STATUS_CUE_TEXTS["thinking"]),
                                "pcm_b64": chime_b64,
                            }
                        )
                    elif kind == "ping":
                        await ws.send_json({"type": "pong"})
        except WebSocketDisconnect:
            return

    return router
