"""Speaking and listening: engines, models, and the line on which sound and text go back and forth."""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.runtime.downloads import DownloadError
from harnass.runtime.engines import EngineError
from harnass.voice import catalog, sound
from harnass.voice.catalog import EngineName
from harnass.voice.host import Ear, HowToSpeak, Speech, Voice, VoiceError, VoiceOverview
from harnass.voice.sentences import Sentences, sentences_of


_STILL_THERE_S = 10
SAMPLE = {
    "": "Hello! This is how I read your answers out.",
    "hi": "नमस्ते! मैं आपके जवाब इस तरह पढ़ूँगी।",
}


class EngineChange(BaseModel):
    """What to do with one build of an engine."""

    engine: EngineName
    kind: str = ""  # empty: the one that suits this computer best
    do: Literal["get", "back", "remove"] = "get"


class ModelChange(BaseModel):
    """What to do with one model."""

    id: str
    do: Literal["get", "pause", "delete"] = "get"


class TryVoice(HowToSpeak):
    """Read a sentence out, to hear a voice before it is saved."""

    text: str = Field(default="", max_length=400)


class LineCommand(BaseModel):
    """One thing that the window wants."""

    type: Literal["listen", "say", "answer", "answer_end", "notice", "stop"]
    text: str = Field(default="", max_length=400_000)
    first: bool = False  # a new answer begins
    on: bool = False


class LineAnswer(BaseModel):
    """How much was taken in."""

    taken: int


class Tried(BaseModel):
    """The sentence was heard."""

    text: str


def build_voice_router(cfg: HarnessConfig, voice: Voice) -> APIRouter:
    router = APIRouter()

    @router.get("/voice", response_model=VoiceOverview)
    async def overview(refresh: bool = False) -> VoiceOverview:
        """Engines, models and what works. With `refresh`, GitHub is asked for newer versions."""
        return await voice.overview(refresh=refresh)

    @router.post("/voice/engine", response_model=VoiceOverview)
    async def change_engine(body: EngineChange) -> VoiceOverview:
        try:
            if body.do == "get":
                voice.get_engine(body.engine, body.kind)
            else:
                await voice.change_engine(body.engine, body.kind, remove=body.do == "remove")
        except EngineError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await voice.overview()

    @router.post("/voice/model", response_model=VoiceOverview)
    async def change_model(body: ModelChange) -> VoiceOverview:
        try:
            if body.do == "get":
                await voice.get_model(body.id)
            elif body.do == "delete":
                await voice.delete_model(body.id)
            else:
                for item in voice.downloads.items():
                    if item.option == body.id:
                        await voice.downloads.pause(item.id)
        except (VoiceError, EngineError, DownloadError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await voice.overview()

    @router.post("/voice/try", response_model=Tried)
    async def try_voice(body: TryVoice) -> Tried:
        """Read a sentence out, and answer when it was heard."""
        problems: list[str] = []
        speaker = catalog.find(body.speaker)
        person = next((p for p in speaker.people if p.id == body.person), None) if speaker else None
        text = body.text or SAMPLE.get(person.code if person else "", SAMPLE[""])
        speech = voice.speak(lambda event: problems.append(event["message"]) if event["type"] == "failed" else None, body)
        speech.add(text)
        speech.finish()
        try:
            await speech.heard()
        except asyncio.CancelledError:
            speech.stop()
            raise
        if problems:
            raise HTTPException(status_code=409, detail=problems[0])
        return Tried(text=text)

    lines: dict[str, Line] = {}

    @router.post("/voice/line")
    async def open_line() -> StreamingResponse:
        """Open the line to one window. Its events come one per line, as long as the window reads them."""
        line = Line(cfg, voice)
        lines[line.id] = line

        async def events() -> AsyncIterator[str]:
            try:
                while True:
                    try:
                        async with asyncio.timeout(_STILL_THERE_S):
                            event: dict[str, Any] | None = await line.out.get()
                    except TimeoutError:
                        event = None  # an empty line, so a window that is gone is noticed
                    yield (json.dumps(event, ensure_ascii=False) if event else "") + "\n"
            finally:
                lines.pop(line.id, None)
                line.close()

        return StreamingResponse(events(), media_type="application/x-ndjson")

    def _line(line_id: str) -> Line:
        if line_id not in lines:
            raise HTTPException(status_code=404, detail="This line is closed.")
        return lines[line_id]

    @router.post("/voice/line/{line_id}", response_model=LineAnswer)
    async def tell(line_id: str, body: list[LineCommand]) -> LineAnswer:
        """What the window wants, in the order in which it happened."""
        for command in body:
            _line(line_id).do(command)
        return LineAnswer(taken=len(body))

    @router.post("/voice/line/{line_id}/sound", response_model=LineAnswer)
    async def take_sound(line_id: str, request: Request) -> LineAnswer:
        """Sound from the microphone of the window: 16 bit, one channel, 16,000 samples a second."""
        line = _line(line_id)
        pcm = await request.body()
        line.take(pcm)
        return LineAnswer(taken=len(pcm))

    return router


class Line:
    """The connection to one window. When the window goes away, its speech and its listening end."""

    def __init__(self, cfg: HarnessConfig, voice: Voice) -> None:
        self.id = secrets.token_hex(8)
        self.out: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._cfg = cfg
        self._voice = voice
        self._ear: Ear | None = None
        self._speech: Speech | None = None
        self._answer = Sentences()
        self.out.put_nowait({"type": "ready", "id": self.id, **voice.works()})

    def close(self) -> None:
        if self._speech and not self._speech.over:
            self._speech.stop()
        self._listen(False)

    def take(self, pcm: bytes) -> None:
        if self._ear:
            self._ear.take(pcm)

    def do(self, what: LineCommand) -> None:
        if what.type == "listen":
            self._listen(what.on)
        elif what.type == "stop":
            if self._speech:
                self._speech.stop()
        elif what.type == "say":  # a whole text, such as an answer from earlier
            self._begin()
            self._add(sentences_of(what.text))
            self._finish()
        elif what.type == "answer":  # the next piece of the answer that is being written
            if what.first or self._speech is None:
                self._begin()
            self._add(self._answer.take(what.text))
        elif what.type == "answer_end":
            self._add(self._answer.end())
            self._finish()
        elif self._cfg.voice_cues:  # a notice: the app waits for the user
            if self._speech is None or self._speech.over:
                self._begin()
            self._add([what.text])

    def _begin(self) -> None:
        self._answer = Sentences()
        self._speech = self._voice.speak(self.out.put_nowait)

    def _add(self, sentences: list[str]) -> None:
        for sentence in sentences:
            if self._speech:
                self._speech.add(sentence)

    def _finish(self) -> None:
        if self._speech:
            self._speech.finish()

    def _listen(self, on: bool) -> None:
        if self._ear and not on:
            self._ear.close()
            self._ear = None
        elif on and self._ear is None:
            self._ear = Ear(self._voice, self.out.put_nowait, self._cfg.voice_pause_ms)
            if sound.recorder():
                self._ear.record()
