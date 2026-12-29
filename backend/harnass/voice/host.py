"""Speaking and listening: starts the engines when they are needed, and stops them afterwards."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.runtime.downloads import Download, DownloadError, DownloadFile, DownloadManager
from harnass.runtime.engines import Engine, EngineError
from harnass.runtime.hardware import Hardware
from harnass.runtime.hub import HubClient
from harnass.runtime.process import EngineProcess
from harnass.voice import catalog, sound
from harnass.voice.builds import ENGINES, VoiceEngine, VoiceEngines
from harnass.voice.catalog import Does, EngineName, Person, VoiceModel
from harnass.voice.utterances import Utterances


Tell = Callable[[dict[str, Any]], None]

_THREADS = max(2, min(4, (os.cpu_count() or 4) // 2))
_START_S = 30
_ANSWER_S = 180
_QUIET_S = 300  # after so long without work, an engine gives its memory back
_LOOK_S = 30
_UPDATE_EVERY_S = 24 * 3600
_NO_SOUND_S = 4
_PARTIAL_EVERY_S = 0.8
_QUICK_S = 0.7  # a model that needs longer does not write along while somebody speaks
# What the voice of versions 0.4.9 to 0.9.1 downloaded, up to 1.1 GB. It never used any of it
_OF_THE_OLD_VOICE = (
    "runtime", "vad", "models/zipformer_en", "models/sense_voice", "models/piper_lessac", "models/kokoro_en",
)  # fmt: skip
# What listening models write when nobody said anything
_NOISE_RE = re.compile(r"\s*(?:[\[(*♪][^\])*♪]*[\])*♪]\s*)+|\s*(?:you|thank you|thanks for watching)[.!]?\s*", re.IGNORECASE)


class VoiceError(RuntimeError):
    """Speaking or listening does not work. The text is written for the user."""


# Where audio.cpp looks for it
_ESPEAK = {
    "linux": [Path("/usr/lib/x86_64-linux-gnu"), Path("/usr/lib/aarch64-linux-gnu"), Path("/usr/lib"), Path("/usr/lib64")],
    "darwin": [Path("/opt/homebrew/lib"), Path("/usr/local/lib")],
}
_HOW_TO_GET_ESPEAK = {
    "linux": "On Ubuntu and Debian, install the package libespeak-ng1.",
    "darwin": "With Homebrew, install espeak-ng.",
    "win32": "Install it, and put its folder into PATH.",
}


def has_espeak() -> bool:
    """Whether eSpeak NG is on this computer, in a place where audio.cpp finds it."""
    if sys.platform == "win32":
        folders = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
        return any((f / name).is_file() for f in folders for name in ("espeak-ng.dll", "libespeak-ng.dll"))
    return any(any(f.glob("libespeak-ng.*")) for f in _ESPEAK.get(sys.platform, []))


def missing(model: VoiceModel) -> str:
    """What a model needs that is not on this computer, in words for the user. Empty when it can run."""
    if not model.needs_espeak or has_espeak():
        return ""
    return f"Needs eSpeak NG, which is not on this computer. {_HOW_TO_GET_ESPEAK.get(sys.platform, '')}".strip()


class Getting(BaseModel):
    """An engine that is being downloaded, or was."""

    kind: str = ""
    running: bool = False
    received: int = 0
    size: int = 0
    error: str = ""


class ModelRow(BaseModel):
    """One model as the page shows it."""

    id: str
    engine: EngineName
    does: Does
    name: str
    about: str
    languages: str
    size: int
    people: list[Person]
    installed: bool
    chosen: bool
    engine_ready: bool
    missing: str  # what it needs from the system first
    download: Download | None = None


class VoiceOverview(BaseModel):
    """Everything about speaking and listening on this computer."""

    engines: list[VoiceEngine]
    getting: dict[str, Getting]
    models: list[ModelRow]
    speaks: bool
    listens: bool
    speaking: bool
    records: Literal["computer", "window"]


class HowToSpeak(BaseModel):
    """Another voice than the one in the settings, to try it."""

    speaker: str = ""
    person: str = ""
    speed: float = 0


class VoiceDownloads(DownloadManager):
    """Downloads voices and listening models, with the same pausing, checking and going on as other models."""

    async def _plan(self, repo: str, option_id: str, *, instead_of: Download | None = None) -> Download:
        model = catalog.find(option_id)
        if model is None:
            raise DownloadError("This voice is not in the list.")
        file = DownloadFile(path=model.path, name=model.file, size=model.size, sha256=model.sha256)
        folder = self._folder() / model.id
        if (folder / file.name).is_file():
            raise DownloadError("You already have this one.")
        return Download(
            id=uuid.uuid4().hex[:12], repo=model.repo, revision=model.revision, option=model.id, name=model.name,
            label="", folder=str(folder), files=[file], size=model.size,
        )  # fmt: skip


class Speech:
    """One text that is read out. Sentences can be added while the first ones are already heard."""

    def __init__(self, voice: Voice, tell: Tell, how: HowToSpeak | None = None) -> None:
        self._voice = voice
        self._tell = tell
        self._how = how
        self._sentences: asyncio.Queue[str | None] = asyncio.Queue()
        # The next sentence is made while one is heard, so there is no gap. More would only cost work after a stop
        self._ready: asyncio.Queue[tuple[str, bytes] | None] = asyncio.Queue(maxsize=2)
        self._work = asyncio.gather(self._make(), self._play())
        self._task = asyncio.ensure_future(self._run())

    def add(self, sentence: str) -> None:
        self._sentences.put_nowait(sentence)

    def finish(self) -> None:
        """Nothing more will be added."""
        self._sentences.put_nowait(None)

    def stop(self) -> None:
        """Be quiet at once."""
        self._work.cancel()

    async def heard(self) -> None:
        """Wait until everything was heard, or it was stopped."""
        await asyncio.wait({self._task})

    @property
    def over(self) -> bool:
        return self._task.done()

    async def _run(self) -> None:
        problem = ""
        try:
            await self._work
        except asyncio.CancelledError:
            pass
        except (VoiceError, EngineError, sound.SoundError) as exc:
            problem = str(exc)
        if problem:
            self._work.cancel()
            self._tell({"type": "failed", "message": problem})
        self._tell({"type": "quiet"})

    async def _make(self) -> None:
        while (sentence := await self._sentences.get()) is not None:
            await self._ready.put((sentence, await self._voice.wav(sentence, self._how)))
        await self._ready.put(None)

    async def _play(self) -> None:
        while (piece := await self._ready.get()) is not None:
            self._tell({"type": "speaking", "text": piece[0]})
            await sound.play(piece[1])


class Ear:
    """Listens, and tells each thing that was said. While the app itself speaks, it does not listen."""

    def __init__(self, voice: Voice, tell: Tell, pause_ms: int) -> None:
        self._voice = voice
        self._tell = tell
        self._cut = Utterances(pause_ms)
        self._said: asyncio.Queue[bytes] = asyncio.Queue()
        self._partial: asyncio.Task[None] | None = None
        self._took = 0.0  # how long the model needed last time
        self._next_partial = self._next_level = 0.0
        self._tasks = [asyncio.create_task(self._write_down())]

    def record(self) -> None:
        """Listen to the microphone of this computer, without the window."""
        self._tasks.append(asyncio.create_task(self._record()))

    def take(self, pcm: bytes) -> None:
        """Take in sound with 16,000 samples a second."""
        if self._voice.speaking:
            self._cut.forget()
            return
        for said in self._cut.take(pcm):
            self._said.put_nowait(said)
        now = time.monotonic()
        if now >= self._next_level:
            self._next_level = now + 0.1
            self._tell({"type": "level", "level": round(min(1.0, self._cut.level * 6), 2), "talking": self._cut.talking})
        idle = self._partial is None or self._partial.done()
        if self._cut.talking and idle and now >= self._next_partial and self._took < _QUICK_S and self._said.empty():
            self._next_partial = now + _PARTIAL_EVERY_S
            self._partial = asyncio.create_task(self._write_along(self._cut.so_far))

    async def _write_along(self, pcm: bytes) -> None:
        with contextlib.suppress(VoiceError, EngineError):
            text = await self._text_of(pcm)
            if text and self._cut.talking:
                self._tell({"type": "heard", "text": text, "final": False})

    async def _write_down(self) -> None:
        while True:
            said = await self._said.get()
            try:
                if text := await self._text_of(said):
                    self._tell({"type": "heard", "text": text, "final": True})
            except (VoiceError, EngineError) as exc:
                self._tell({"type": "failed", "message": str(exc)})

    async def _text_of(self, pcm: bytes) -> str:
        begun = time.monotonic()
        text = await self._voice.text_of(sound.wav_of(pcm))
        self._took = time.monotonic() - begun
        return text

    async def _record(self) -> None:
        begun = time.monotonic()
        silent = asyncio.get_running_loop().call_later(
            _NO_SOUND_S, self._tell, {"type": "failed", "message": "No microphone answers. Is one connected and switched on?"}
        )
        anything = False
        try:
            async for piece in sound.record():
                silent.cancel()
                anything = anything or any(piece)
                if begun and not anything and time.monotonic() - begun > _NO_SOUND_S:
                    begun = 0.0
                    self._tell({"type": "failed", "message": "The microphone sends only silence. Is it muted?"})
                self.take(piece)
        except (sound.SoundError, OSError) as exc:
            self._tell({"type": "failed", "message": str(exc)})
        finally:
            silent.cancel()

    def close(self) -> None:
        for task in (*self._tasks, self._partial):
            if task is not None:
                task.cancel()


class Voice:
    """The one place that speaks and listens."""

    def __init__(self, config: HarnessConfig, hub: HubClient, hardware: Callable[[], Awaitable[Hardware]]) -> None:
        self._config = config
        self._folder = config.voice_dir
        self.engines = VoiceEngines(config, hardware)
        self.downloads = VoiceDownloads(hub, lambda: self._folder / "models", self._folder / "downloads.json", self._keep)
        self.getting: dict[str, Getting] = {}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(_ANSWER_S, connect=10))
        self._running: dict[EngineName, tuple[list[str], EngineProcess]] = {}
        self._locks: dict[EngineName, asyncio.Lock] = {name: asyncio.Lock() for name in ENGINES}
        self._used: dict[EngineName, float] = {}
        self._speech: Speech | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._processor_only = False  # after the graphics chip failed

    @staticmethod
    async def _keep(path: Path) -> str:
        return path.parent.name

    # ------------------------------------------------------------ what is here

    def file_of(self, model: VoiceModel) -> Path:
        return self._folder / "models" / model.id / model.file

    def has(self, model: VoiceModel) -> bool:
        return self.file_of(model).is_file()

    def _chosen(self, does: Does, wanted: str = "") -> VoiceModel | None:
        """The model the user chose, else any other one that is here and can work."""
        wanted = wanted or (self._config.voice_speaker if does == "speak" else self._config.voice_listener)
        here = [m for m in catalog.MODELS if m.does == does and self.has(m) and self.engines.program(m.engine) and not missing(m)]
        return next((m for m in here if m.id == wanted), here[0] if here else None)

    async def overview(self, *, refresh: bool = False) -> VoiceOverview:
        engines = await self.engines.overview(self._client, refresh=refresh)
        ready = {e.name for e in engines if e.ready}
        speaker, listener = self._chosen("speak"), self._chosen("listen")
        downloads = {d.option: d for d in self.downloads.items() if d.state != "done"}
        rows = [
            ModelRow(
                **m.model_dump(include={"id", "engine", "does", "name", "about", "languages", "size", "people"}),
                installed=self.has(m), chosen=m in (speaker, listener), engine_ready=m.engine in ready,
                download=downloads.get(m.id), missing=missing(m),
            )
            for m in catalog.MODELS
        ]  # fmt: skip
        return VoiceOverview(
            engines=engines, getting=self.getting, models=rows, speaking=self.speaking, **self.works())

    def works(self) -> dict[str, Any]:
        """What the window has to know before it speaks or listens. Asks nobody, so it is quick."""
        return {
            "speaks": self._chosen("speak") is not None and sound.player() is not None,
            "listens": self._chosen("listen") is not None,
            "records": "computer" if sound.recorder() else "window",
        }

    # ------------------------------------------------------------ getting engines and models

    def get_engine(self, name: EngineName, kind: str = "") -> None:
        """Download an engine in the background: the wanted build, else the one that suits this computer."""
        if self.getting.get(name, Getting()).running:
            return
        state = self.getting[name] = Getting(kind=kind, running=True)
        self._keep_task(self._get_engine(name, kind, state))

    async def change_engine(self, name: EngineName, kind: str, *, remove: bool) -> None:
        """Remove a build, or go back to the version before. A program that still runs could not be deleted on Windows."""
        if self._busy(name) or self.getting.get(name, Getting()).running:
            raise EngineError(f"{name} is working right now. Wait a moment, or stop it first.")
        await self._stop(name)
        if remove:
            self.engines.remove(name, kind)
        else:
            self.engines.go_back(name, kind)

    async def _get_engine(self, name: EngineName, kind: str, state: Getting) -> None:
        try:
            build = await self.engines.pick(self._client, name, kind)
            state.kind, state.size = build.kind, build.size_bytes
            await self.engines.install(self._client, name, build, lambda received: setattr(state, "received", received))
            self._processor_only = False
        except (EngineError, DownloadError, OSError) as exc:
            state.error = str(exc)
        finally:
            state.running = False

    async def get_model(self, model_id: str) -> None:
        """Download a model, and its engine too when there is none yet."""
        model = catalog.find(model_id)
        if model is None:
            raise VoiceError("This model is not in the list.")
        if problem := missing(model):
            raise VoiceError(problem)
        if self.engines.program(model.engine) is None:
            self.get_engine(model.engine)
        if not self.has(model):
            await self.downloads.start(model.repo, model.id)

    async def delete_model(self, model_id: str) -> None:
        """Cancel the download of a model, or delete it."""
        model = catalog.find(model_id)
        if model is None:
            raise VoiceError("This model is not in the list.")
        for item in [d for d in self.downloads.items() if d.option == model.id]:
            await self.downloads.remove(item.id)
        if self.has(model):
            if self._busy(model.engine):
                raise VoiceError("Voice is working right now. Stop it first.")
            await self._stop(model.engine)
            self.file_of(model).unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                self.file_of(model).parent.rmdir()

    # ------------------------------------------------------------ the engine programs

    def _busy(self, name: EngineName) -> bool:
        return self.speaking and name == "audio.cpp" or self._locks[name].locked()

    def _command(self, name: EngineName, model: VoiceModel) -> tuple[Engine, list[str]]:
        engine = self.engines.program(name)
        if engine is None:
            raise VoiceError(f"{name} is not on this computer yet. Get it under Models, Voice.")
        if name == "whisper.cpp":
            return engine, ["-m", str(self.file_of(model)), "-t", str(_THREADS), "-l", "auto", "-nt", "-sns"]
        backend = "cpu" if self._processor_only else engine.kind or "vulkan"
        models = [
            {"id": m.id, "family": m.family, "path": str(self.file_of(m)), "task": "tts" if m.does == "speak" else "asr", "mode": "offline"}
            for m in catalog.MODELS
            if m.engine == name and self.has(m)
        ]
        plan = {"backend": backend, "threads": _THREADS, "lazy_load": True, "max_loaded_models": 2, "models": models}
        file = self._folder / "audio.cpp.json"
        text = json.dumps(plan, indent=1)
        if not file.is_file() or file.read_text(encoding="utf-8") != text:
            file.write_text(text, encoding="utf-8")
        # What it runs with is part of the command, so a new model or another backend starts it anew
        return engine, ["--config", str(file), "--no-ui", "--backend", backend, "--threads", str(_THREADS)]

    async def _address(self, model: VoiceModel) -> str:
        """Start the engine of a model if it is not running yet, and return where it answers."""
        name = model.engine
        engine, arguments = self._command(name, model)
        here = sorted(m.id for m in catalog.MODELS if m.engine == name and self.has(m)) if name == "audio.cpp" else [model.id]
        wanted = [engine.path, *arguments, *here]
        async with self._locks[name]:
            self._used[name] = time.monotonic()
            before = self._running.get(name)
            if before and before[0] == wanted and before[1].running:
                return before[1].url
            await self._stop(name)
            process = EngineProcess(engine, arguments, self._folder / f"{name}.log")
            await process.start()
            self._running[name] = (wanted, process)
            try:
                async with asyncio.timeout(_START_S):
                    await process.wait_until_ready(self._client, lambda _: None)
            except TimeoutError as exc:
                await self._stop(name)
                raise VoiceError(f"{name} did not start within {_START_S} seconds.") from exc
            return process.url

    async def _stop(self, name: EngineName) -> None:
        if before := self._running.pop(name, None):
            await before[1].stop(at_most_s=3)

    async def _ask(self, model: VoiceModel, path: str, **what: Any) -> httpx.Response:
        """Ask the engine. When the graphics chip fails, the processor does it from then on."""
        for last in (False, True):
            address = await self._address(model)
            process = self._running[model.engine][1]
            try:
                response = await self._client.post(f"{address}{path}", headers=process.headers, **what)
            except httpx.HTTPError as exc:
                reason = await process.failure() if await process.ended(0.5) else "it did not answer"
                problem = f"{model.engine} stopped: {reason}"
                cause: Exception | None = exc
            else:
                self._used[model.engine] = time.monotonic()
                if response.status_code == 200:
                    return response
                problem, cause = f"{model.engine} could not do it: {_message(response)}", None
                if response.status_code < 500:
                    raise VoiceError(problem)
            if last or self._processor_only or model.engine != "audio.cpp":
                raise VoiceError(problem) from cause
            self._processor_only = True
        raise AssertionError("unreachable")

    # ------------------------------------------------------------ speaking

    @property
    def speaking(self) -> bool:
        return self._speech is not None and not self._speech.over

    async def wav(self, text: str, how: HowToSpeak | None = None) -> bytes:
        """Turn one sentence into sound."""
        how = how or HowToSpeak(person=self._config.voice_person, speed=self._config.voice_speed)
        model = self._chosen("speak", how.speaker)
        if model is None:
            raise VoiceError("There is no voice on this computer yet. Get one under Models, Voice.")
        person, language = catalog.person_for(model, how.person, text)
        response = await self._ask(
            model, "/v1/audio/speech",
            json={
                "model": model.id, "input": text, "voice": person, "language": language,
                "speed": how.speed or 1.0, "response_format": "wav",
            },
        )  # fmt: skip
        return response.content

    def speak(self, tell: Tell, how: HowToSpeak | None = None) -> Speech:
        """Begin to read something out. What was read until now stops."""
        self.be_quiet()
        self._speech = Speech(self, tell, how)
        return self._speech

    def be_quiet(self) -> None:
        if self._speech is not None:
            self._speech.stop()

    # ------------------------------------------------------------ listening

    async def text_of(self, wav: bytes) -> str:
        """Write down what is said in a WAV file."""
        model = self._chosen("listen")
        if model is None:
            raise VoiceError("There is no model that listens on this computer yet. Get one under Models, Voice.")
        file = {"file": ("speech.wav", wav, "audio/wav")}
        language = self._config.voice_language
        if model.engine == "whisper.cpp":
            fields = {"response_format": "json", "temperature": "0.0", **({"language": language} if language else {})}
            response = await self._ask(model, "/inference", files=file, data=fields)
        else:
            response = await self._ask(model, "/v1/audio/transcriptions", files=file, data={"model": model.id})
        try:
            text = " ".join(str(response.json()["text"]).split())
        except (ValueError, KeyError, TypeError) as exc:
            raise VoiceError(f"{model.engine} sent an unexpected answer.") from exc
        return "" if _NOISE_RE.fullmatch(text) else text

    # ------------------------------------------------------------ the whole time

    def watch(self) -> None:
        """Give back memory after a quiet time, and update the engines once a day if the user wants that."""
        self._keep_task(self._watch())

    async def _watch(self) -> None:
        for name in _OF_THE_OLD_VOICE:
            await asyncio.to_thread(shutil.rmtree, self._folder / name, ignore_errors=True)
        looked = float("-inf")
        while True:
            now = time.monotonic()
            for name in list(self._running):
                if not self._busy(name) and now - self._used.get(name, 0) > _QUIET_S:
                    await self._stop(name)
            if self._config.engine_auto_update and now - looked >= _UPDATE_EVERY_S:
                looked = now
                with contextlib.suppress(EngineError, OSError):  # it tries again tomorrow
                    await self._update()
            await asyncio.sleep(_LOOK_S)

    async def _update(self) -> None:
        for engine in await self.engines.overview(self._client):
            for row in engine.builds:
                if row.update and engine.name not in self._running:
                    self.get_engine(engine.name, row.id)
                    break

    def _keep_task(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        """Stop everything. No engine outlives the app."""
        self.be_quiet()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.wait(set(self._tasks))
        await self.downloads.close()
        for name in list(self._running):
            await self._stop(name)
        await self._client.aclose()


def _message(response: httpx.Response) -> str:
    """The reason in an error answer, in whatever way the engine wrote it."""
    try:
        body = response.json()
        error = body.get("error", body)
        return str(error.get("message") if isinstance(error, dict) else error)[:300]
    except (ValueError, AttributeError):
        return response.text.strip()[:300] or f"error {response.status_code}"
