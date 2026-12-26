"""Tests for Phase 7: voice chunker, asset checksum verification, and `/ws/voice` protocol."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from fastapi.testclient import TestClient

from harnass.config import HarnessConfig
from harnass.engine.voice_chunker import VoiceClauseChunker, strip_markdown_for_speech
from harnass.runtime import voice_assets
from harnass.runtime.voice_worker import cpu_thread_budget
from harnass.server import create_app


def test_strip_markdown_and_clause_chunker_handles_code_blocks() -> None:
    cleaned = strip_markdown_for_speech("**Hello** check [docs](https://example.com) and `free -h`.")
    assert "https://" not in cleaned
    assert "`" not in cleaned
    assert "*" not in cleaned
    assert "docs" in cleaned

    chunker = VoiceClauseChunker()
    out1 = chunker.feed("Here is a quick check of your system memory, and then ")
    assert out1 and "system memory" in out1[0]

    out2 = chunker.feed("we can run it.\n```bash\nfree -h\necho secret_raw_code\n```\nDone.")
    joined = " ".join(out2)
    assert "secret_raw_code" not in joined
    assert "written the code on screen" in joined
    assert "Done." in joined
    assert chunker.flush() == []


def test_voice_assets_sha256_and_thread_cap(tmp_path: Path) -> None:
    sample = tmp_path / "model.onnx"
    sample.write_bytes(b"fake-onnx")
    good_hash = hashlib.sha256(b"fake-onnx").hexdigest()
    assert voice_assets.verify_sha256(sample, good_hash) is True
    assert voice_assets.verify_sha256(sample, "0" * 64) is False
    assert 1 <= cpu_thread_budget() <= 3


def test_voice_routes_and_websocket_state_machine(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    app = create_app(cfg)
    with TestClient(app) as client:
        st = client.get("/voice/status")
        assert st.status_code == 200
        assert st.json()["active_preset"] == "fast"
        assert len(st.json()["presets"]) == 3

        tst = client.post("/voice/test", json={"text": "Testing audio"})
        assert tst.status_code == 200 and tst.json()["ok"] is True

        with client.websocket_connect("/ws/voice") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["chime_pcm_b64"]

            ws.send_json({"type": "llm_delta", "text": "Hello there. ", "gen": 0})
            clause = ws.receive_json()
            assert clause["type"] == "speak_clause"
            assert clause["text"] == "Hello there."

            ws.send_json({"type": "cue", "key": "editing"})
            cue = ws.receive_json()
            assert cue["type"] == "cue"
            assert "Editing" in cue["text"]

            ws.send_json({"type": "barge_in"})
            cancelled = ws.receive_json()
            assert cancelled["type"] == "cancelled"

            # Energy VAD frame -> speech_start
            loud_pcm = struct.pack("<320h", *([8000] * 320))
            ws.send_bytes(loud_pcm)
            started = ws.receive_json()
            assert started["type"] == "speech_start"
