"""Tests for zero-system-prompt-token Chat mode anti-hallucination and grounding."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import chat_grounding, doc_lookup
from harnass.engine.constitution import CONSTITUTION
from harnass.engine.prompt import CHAT_SYSTEM_PROMPT
from harnass.models import Attachment, DocumentSource, Passage
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore


class _FakeEngine(BaseProviderAdapter):
    def __init__(self, reply: str = "Here is the answer.") -> None:
        self.requests: list[ProviderRequest] = []
        self.reply = reply

    async def list_models(self):
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta=self.reply)


def _parse_sse_done(raw_sse: str) -> dict:
    for block in raw_sse.split("\n\n"):
        if "event: done" in block:
            for line in block.splitlines():
                if line.startswith("data: "):
                    return json.loads(line[6:])
    raise AssertionError(f"No done event in SSE:\n{raw_sse}")


def test_chat_system_prompt_is_completely_unchanged() -> None:
    assert CHAT_SYSTEM_PROMPT == f"{CONSTITUTION}\n\n" + (
        "Do exactly what the latest message asks, in its language and form. "
        "Be brief and direct."
    )


def test_deterministic_calculator_accuracy_and_no_prose_false_positives() -> None:
    pct = chat_grounding.try_calculate("What is 18.5% of 43,250?")
    assert pct is not None
    assert "8,001.25" in pct.formatted
    assert "[Verified calculation:" in pct.turn_note

    expr = chat_grounding.try_calculate("calculate sqrt(144) + 37 * 89")
    assert expr is not None
    assert "= 3,305" in expr.formatted

    # Must NEVER fire on prose, bare years, or file/version descriptions
    assert chat_grounding.try_calculate("Tell me about Ubuntu 24.04") is None
    assert chat_grounding.try_calculate("2026") is None
    assert chat_grounding.try_calculate("Write a 3 + 2 paragraph essay about cats") is None


def test_freshness_web_rule_nudge_and_turn_hint() -> None:
    nudge, note = chat_grounding.check_freshness("What is the latest Python release in 2026?", web_enabled=False)
    assert nudge is True and note == ""

    nudge_on, note_on = chat_grounding.check_freshness("What is the latest Python release in 2026?", web_enabled=True)
    assert nudge_on is False and "call `web`" in note_on

    nudge_plain, note_plain = chat_grounding.check_freshness("Rewrite this sentence more politely: send the file.", web_enabled=False)
    assert nudge_plain is False and note_plain == ""


def test_verify_chat_answer_catches_fabricated_urls_and_unverified_quotes() -> None:
    sources = [
        DocumentSource(
            file="handbook.pdf",
            unit="page",
            how="found",
            passages=[
                Passage(
                    place="4",
                    text="Members must lock the main gate before nine in the evening. More at https://club.org/rules.",
                )
            ],
        )
    ]

    # Clean grounded answer: matching quote + matching URL
    ok = chat_grounding.verify_chat_answer(
        'According to the handbook, "Members must lock the main gate before nine" (https://club.org/rules).',
        sources=sources,
    )
    assert ok is not None
    assert ok.status == "grounded"
    assert ok.unverified_urls == []
    assert ok.verified_quotes == 1
    assert ok.unverified_quotes == 0

    # Fabricated URL + altered quote -> check_sources
    bad = chat_grounding.verify_chat_answer(
        'It states "Members never lock the back gate after midnight" at https://fake-invented-site.io/secret.',
        sources=sources,
    )
    assert bad is not None
    assert bad.status == "check_sources"
    assert bad.unverified_urls == ["https://fake-invented-site.io/secret"]
    assert bad.unverified_quotes == 1

    # Code blocks with localhost/example URLs are ignored
    code_ok = chat_grounding.verify_chat_answer(
        "Run:\n```bash\ncurl https://unseen-api.dev/v1\n```",
        sources=sources,
    )
    assert code_ok is not None
    assert code_ok.unverified_urls == []


@pytest.mark.asyncio
async def test_honest_doc_miss_note_in_doc_lookup(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    try:
        doc_file = tmp_path / "garden.txt"
        body = "\n".join(f"Line {i}: watering tomatoes and compost tips." for i in range(120))
        doc_file.write_text(body, encoding="utf-8")
        att = Attachment(
            id="d1",
            name="garden.txt",
            kind="text",
            mime="text/plain",
            size=len(body),
            path=str(doc_file),
            tokens=900,
            use="parts",
        )
        await doc_lookup.index(store, "s1", [att], 1)
        found_block, _ = await doc_lookup.look_up(store, "s1", "What is the nuclear quantum eigenvalue?", 4096, [], [att])
        assert doc_lookup.DOC_MISS_NOTE in found_block

        # Generic overview question with no specific keywords should NOT get miss warning
        generic_block, _ = await doc_lookup.look_up(store, "s1", "What is this about?", 4096, [], [att])
        assert doc_lookup.DOC_MISS_NOTE not in generic_block
    finally:
        await store.close()


def test_adaptive_temperature_and_grounding_sse_in_chat_mode(tmp_path: Path) -> None:
    engine = _FakeEngine()
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg", auto_index_graph=False)
    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: engine})

    with TestClient(app) as client:
        sess = client.post(
            "/sessions",
            json={"active_model_id": "test-model", "provider": "lmstudio", "chat_only": True, "web_enabled": False},
        ).json()
        sid = sess["id"]

        # 1. Casual chat turn: temperature stays None (model default) and no grounding payload bloat
        engine.reply = "Hello! Doing great."
        r1 = client.post(f"/sessions/{sid}/chat", json={"message": "hi how are you"})
        assert r1.status_code == 200
        assert engine.requests[-1].temperature is None
        done1 = _parse_sse_done(r1.text)
        assert "grounding" not in done1

        # 2. Math turn: deterministic calc note injected + low temperature (0.2) + calc_note in done.grounding
        engine.reply = "That comes out to 8,001.25."
        r2 = client.post(f"/sessions/{sid}/chat", json={"message": "18.5% of 43,250"})
        assert r2.status_code == 200
        assert engine.requests[-1].temperature == 0.2
        assert "8,001.25" in str(engine.requests[-1].messages[-1]["content"])
        done2 = _parse_sse_done(r2.text)
        assert "8,001.25" in done2["grounding"]["calc_note"]

        # 3. Time-sensitive query with Web OFF + invented URL -> freshness_nudge + unverified_urls
        engine.reply = "Check https://totally-made-up-domain.xyz/news for the 2026 price."
        r3 = client.post(f"/sessions/{sid}/chat", json={"message": "What is the current RTX 5090 price today?"})
        done3 = _parse_sse_done(r3.text)
        assert done3["grounding"]["freshness_nudge"] is True
        assert done3["grounding"]["unverified_urls"] == ["https://totally-made-up-domain.xyz/news"]
