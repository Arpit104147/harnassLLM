"""Speaking and listening: engines with updates, models, the programs behind them, and the line to the window."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
import tarfile
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig
from harnass.runtime.downloads import DownloadError
from harnass.runtime.engines import EngineError
from harnass.runtime.hardware import Chip, Hardware
from harnass.runtime.hub import HubClient
from harnass.server import create_app
from harnass.voice import builds, catalog, host, sound
from harnass.voice.host import Ear, HowToSpeak, Voice, VoiceError
from tests.fakes import voice_engine
from tests.fakes.hub import FakeHub
from tests.test_voice_words import tone


MODEL_BYTES = b"a small model " * 200_000


class GitHub:
    """Releases of both engines, to change at will."""

    def __init__(self) -> None:
        self.releases: dict[str, list[dict[str, Any]]] = {"0xShug0/audio.cpp": [], "ggml-org/whisper.cpp": []}
        self.files: dict[str, bytes] = {}
        self.down = False
        self.asked = 0

    def publish(self, repo: str, tag: str, *names: str, program: str, works: bool = True, prerelease: bool = False) -> None:
        assets = []
        for name in names:
            script = f"#!/bin/sh\nexec '{sys.executable}' '{voice_engine.__file__}' \"$@\"\n" if works else "#!/bin/sh\necho 'no such chip'; exit 1\n"
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w:gz") as tar:
                info = tarfile.TarInfo(f"inside/{program}")
                info.size, info.mode = len(script), 0o755
                tar.addfile(info, io.BytesIO(script.encode()))
            self.files[f"/{tag}/{name}"] = data.getvalue()
            digest = "sha256:" + hashlib.sha256(data.getvalue()).hexdigest()
            assets.append({"name": name, "size": len(data.getvalue()), "digest": digest, "browser_download_url": f"https://files/{tag}/{name}"})
        self.releases[repo].insert(0, {"tag_name": tag, "published_at": "2026-12-21T00:00:00Z", "prerelease": prerelease, "assets": assets})

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no internet")
        if request.url.host == "files":
            return httpx.Response(200, content=self.files[request.url.path])
        self.asked += 1
        return httpx.Response(200, json=self.releases["/".join(request.url.path.split("/")[2:4])])


def audio(github: GitHub, tag: str, **options: Any) -> None:
    names = [f"audio-{tag}-bin-ubuntu-x64-{kind}.tar.gz" for kind in ("cpu", "cpu-portable", "vulkan", "vulkan-portable", "cuda12.4")]
    github.publish("0xShug0/audio.cpp", tag, *names, program="audiocpp_server", **options)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    monkeypatch.setattr(builds, "machine_name", lambda: "x64")
    monkeypatch.setattr(builds, "sys", SimpleNamespace(platform="linux"))  # the releases below are for such a computer
    fake = GitHub()
    audio(fake, "v0.9.9")
    fake.publish("ggml-org/whisper.cpp", "v1.9.6", program="")
    fake.publish("ggml-org/whisper.cpp", "b5907", "whisper-bin-ubuntu-x64.tar.gz", "whisper-bin-x64.zip", program="whisper-server", prerelease=True)
    return fake


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HarnessConfig:
    monkeypatch.setenv("VOICE_LOG", str(tmp_path / "asked.txt"))
    return HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "config")


@pytest.fixture
def heard(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The loudspeaker: how long each sound was, that was played to its end."""
    played: list[float] = []

    async def play(wav: bytes) -> None:
        await asyncio.sleep(0.03)
        played.append(sound.seconds_of(wav))

    monkeypatch.setattr(sound, "play", play)
    monkeypatch.setattr(sound, "player", lambda: ["player"])
    monkeypatch.setattr(sound, "recorder", lambda: None)
    monkeypatch.setattr(host, "has_espeak", lambda: True)
    return played


async def hardware() -> Hardware:
    return Hardware(machine="x64", chips=[Chip(vendor="intel", name="Iris Xe")], vulkan=True)


@pytest.fixture
async def voice(config: HarnessConfig, github: GitHub, heard: list[float]) -> AsyncIterator[Voice]:
    made = Voice(config, HubClient("http://127.0.0.1:1"), hardware)
    made._client = httpx.AsyncClient(mounts={"https://": httpx.MockTransport(github.answer)}, timeout=10)
    yield made
    await made.close()


def asked(config: HarnessConfig, kind: str) -> list[dict[str, Any]]:
    log = config.resolve_workspace() / "asked.txt"
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return [line for line in lines if kind in line]


async def until(true: Callable[[], bool]) -> None:
    async with asyncio.timeout(8):
        while not true():
            await asyncio.sleep(0.01)


async def get_engine(voice: Voice, name: catalog.EngineName = "audio.cpp", kind: str = "") -> str:
    voice.get_engine(name, kind)
    await until(lambda: not voice.getting[name].running)
    return voice.getting[name].error


def have(voice: Voice, *ids: str) -> None:
    for model_id in ids:
        model = catalog.find(model_id)
        assert model
        voice.file_of(model).parent.mkdir(parents=True, exist_ok=True)
        voice.file_of(model).write_bytes(b"model")


# ---------------------------------------------------------------- engines


@pytest.mark.parametrize(
    ("platform", "machine", "audio_kinds", "whisper_file"),
    [
        ("linux", "x64", ["vulkan", "cpu"], "whisper-bin-ubuntu-x64.tar.gz"),
        ("linux", "arm64", ["cpu"], "whisper-bin-ubuntu-arm64.tar.gz"),
        ("win32", "x64", ["vulkan", "cpu"], "whisper-bin-x64.zip"),
        ("win32", "arm64", [], "whisper-bin-win-cpu-arm64.zip"),
        ("darwin", "arm64", ["metal"], ""),
        ("darwin", "x64", ["cpu"], ""),
    ],
)
def test_the_real_file_names_are_understood(platform: str, machine: str, audio_kinds: list[str], whisper_file: str) -> None:
    """These are the names of audio.cpp v0.9.9 and whisper.cpp b5907."""
    audio_names = [
        *(f"ubuntu-x64-{k}.tar.gz" for k in ("cpu", "cpu-portable", "cuda13.0-colab", "rocm10.0.0-test", "vulkan", "vulkan-portable")),
        *(f"windows-x64-{k}.zip" for k in ("cpu", "cpu-portable", "cuda12.4", "vulkan-portable", "vulkan")),
        "ubuntu-arm64-cpu-portable.tar.gz", "macos-arm64-metal.tar.gz", "macos-x64-cpu.tar.gz",
    ]  # fmt: skip
    whisper_names = [
        "whisper-b5907-xcframework.zip", "whisper-bin-ubuntu-arm64.tar.gz", "whisper-bin-ubuntu-x64.tar.gz", "whisper-bin-win-cpu-arm64.zip",
        "whisper-bin-win-cuda-12.4.0-x64.zip", "whisper-bin-win-cuda-13.5-arm64.zip", "whisper-bin-win-opencl-adreno-arm64.zip",
        "whisper-bin-Win32.zip", "whisper-bin-x64.zip", "whisper-blas-bin-x64.zip",
    ]  # fmt: skip
    read = [
        {"name": n, "size": 1, "digest": "sha256:0", "browser_download_url": n}
        for n in [*(f"audio-v0.9.9-bin-{a}" for a in audio_names), "audio-v0.9.9-lib-ubuntu-x64-cpu.tar.gz", *whisper_names]
    ]
    found = builds.read_builds("audio.cpp", read, "v0.9.9", machine=machine, platform=platform)
    assert [b.kind for b in found] == audio_kinds
    if platform != "darwin":
        assert all("portable" in b.files[0].file for b in found)  # they run on more computers
    whisper = builds.read_builds("whisper.cpp", read, "b5907", machine=machine, platform=platform)
    assert [b.files[0].file for b in whisper] == ([whisper_file] if whisper_file else [])


def test_versions_are_ordered() -> None:
    names = ["v0.9.10", "v0.9.9", "v0.9.10-preview", "v0.10.0"]
    assert sorted(names, key=builds.numbers) == ["v0.9.9", "v0.9.10-preview", "v0.9.10", "v0.10.0"]


async def test_an_engine_is_downloaded_updated_and_taken_back(voice: Voice, github: GitHub, config: HarnessConfig) -> None:
    first = (await voice.overview()).engines[0]
    assert (first.version, first.ready) == ("v0.9.9", False)
    assert [(b.id, b.recommended, b.installed) for b in first.builds] == [("vulkan", True, ""), ("cpu", False, "")]
    assert await get_engine(voice) == ""
    program = voice.engines.program("audio.cpp")
    assert program and program.kind == "vulkan" and program.release == "v0.9.9"

    audio(github, "v0.9.10-preview")
    assert not (await voice.overview(refresh=True)).engines[0].update  # a preview is only for "newest build"
    audio(github, "v0.9.10")
    row = (await voice.overview(refresh=True)).engines[0].builds[0]
    assert (row.installed, row.update) == ("v0.9.9", True)
    assert await get_engine(voice, kind="vulkan") == ""
    row = (await voice.overview()).engines[0].builds[0]
    assert (row.installed, row.previous, row.update) == ("v0.9.10", "v0.9.9", False)

    have(voice, "kokoro")
    await voice.wav("Hello")
    process = voice._running["audio.cpp"][1]
    await voice.change_engine("audio.cpp", "vulkan", remove=False)
    assert not process.running  # what still runs could not be deleted on Windows
    row = (await voice.overview()).engines[0].builds[0]
    assert (row.installed, row.previous, row.update) == ("v0.9.9", "", True)
    with pytest.raises(EngineError, match="no earlier version"):
        voice.engines.go_back("audio.cpp", "vulkan")
    voice.getting["audio.cpp"].running = True
    with pytest.raises(EngineError, match="working right now"):
        await voice.change_engine("audio.cpp", "vulkan", remove=True)
    voice.getting["audio.cpp"].running = False
    await voice.change_engine("audio.cpp", "vulkan", remove=True)
    assert voice.engines.program("audio.cpp") is None and not (await voice.overview()).engines[0].ready


async def test_only_two_versions_stay(voice: Voice, github: GitHub, config: HarnessConfig) -> None:
    for version in ("v0.9.9", "v0.9.10", "v0.9.11"):
        audio(github, version)
        await voice.overview(refresh=True)
        assert await get_engine(voice, kind="cpu") == ""
    assert sorted(p.name for p in (config.voice_dir / "engines" / "audio.cpp").glob("cpu-*")) == ["cpu-v0.9.10", "cpu-v0.9.11"]


async def test_whisper_finds_its_build_beside_the_version(voice: Voice) -> None:
    """Its version v1.9.6 has no files, and the release with the files calls itself a preview."""
    engine = (await voice.overview()).engines[1]
    assert (engine.version, [b.id for b in engine.builds], engine.problem) == ("b5907", ["cpu"], "")


async def test_a_program_that_does_not_run_is_not_kept(voice: Voice, github: GitHub, config: HarnessConfig) -> None:
    audio(github, "v0.9.10", works=False)
    assert "does not run on this computer: no such chip" in await get_engine(voice)
    assert voice.engines.program("audio.cpp") is None
    assert not list((config.voice_dir / "engines" / "audio.cpp").glob("*-v*"))


async def test_a_damaged_download_and_no_internet(voice: Voice, github: GitHub) -> None:
    for name in github.files:
        github.files[name] = github.files[name][:-1] + b"x"
    assert "damaged" in await get_engine(voice)
    github.down = True
    engine = (await voice.overview(refresh=True)).engines[0]
    assert engine.problem == "GitHub cannot be reached. Check the internet connection." and engine.version == "v0.9.9"


async def test_the_answer_of_github_is_kept_for_a_day(voice: Voice, github: GitHub) -> None:
    await voice.overview()
    await voice.overview()
    assert github.asked == 2  # once for each engine


async def test_an_engine_that_the_user_built(voice: Voice, config: HarnessConfig, tmp_path: Path) -> None:
    config.voice_programs = {"whisper.cpp": str(tmp_path / "gone" / "whisper-server")}
    engine = (await voice.overview()).engines[1]
    assert engine.own_problem == "This file does not exist." and not engine.ready
    own = tmp_path / "whisper-server"
    own.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{voice_engine.__file__}' \"$@\"\n")
    own.chmod(0o755)
    config.voice_programs = {"whisper.cpp": str(own)}
    have(voice, "whisper-base")
    config.voice_language = "hi"
    assert await voice.text_of(sound.wav_of(b"\0" * 3200)) == "Hello there."
    assert asked(config, "heard")[0] | {"heard": 0} == {"heard": 0, "at": "/inference", "language": "hi"}


# ---------------------------------------------------------------- models


@pytest.fixture
def small_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeHub]:
    """Kokoro, but small enough to download in a test."""
    kokoro = catalog.find("kokoro")
    assert kokoro
    small = kokoro.model_copy(update={"size": len(MODEL_BYTES), "sha256": hashlib.sha256(MODEL_BYTES).hexdigest()})
    monkeypatch.setattr(catalog, "MODELS", (small, *catalog.MODELS[1:]))
    with FakeHub() as hub:
        hub.add(small.repo, {small.path: MODEL_BYTES})
        hub.models[small.repo]["sha"] = small.revision
        yield hub


async def test_a_voice_brings_its_engine_along(voice: Voice, small_model: FakeHub) -> None:
    voice.downloads._hub = HubClient(small_model.url)
    await voice.get_model("kokoro")
    await until(lambda: not voice.getting["audio.cpp"].running and voice.works()["speaks"])
    kokoro = catalog.find("kokoro")
    assert kokoro and voice.file_of(kokoro).read_bytes() == MODEL_BYTES
    row = (await voice.overview()).models[0]
    assert (row.installed, row.chosen, row.engine_ready, row.download) == (True, True, True, None)
    with pytest.raises(DownloadError, match="already have"):
        await voice.downloads.start(kokoro.repo, "kokoro")
    await voice.delete_model("kokoro")
    assert not voice.file_of(kokoro).exists() and not voice.works()["speaks"]
    with pytest.raises(VoiceError, match="not in the list"):
        await voice.get_model("../../etc")


async def test_another_voice_stands_in_when_the_chosen_one_is_gone(voice: Voice, config: HarnessConfig) -> None:
    await get_engine(voice)
    have(voice, "supertonic")
    assert config.voice_speaker == "kokoro"
    chosen = [m.id for m in (await voice.overview()).models if m.chosen]
    assert chosen == ["supertonic"]


async def test_a_voice_that_lacks_espeak_is_not_used(voice: Voice, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, macOS and many Linux systems it is missing, and Kokoro cannot say a word."""
    await get_engine(voice)
    have(voice, "kokoro")
    monkeypatch.setattr(host, "has_espeak", lambda: False)
    kokoro, supertonic = (await voice.overview()).models[:2]
    assert "Needs eSpeak NG" in kokoro.missing and not kokoro.chosen and not supertonic.missing
    assert not voice.works()["speaks"]
    with pytest.raises(VoiceError, match="Needs eSpeak NG, which is not on this computer"):
        await voice.get_model("kokoro")
    have(voice, "supertonic")
    assert voice.works()["speaks"] and await voice.wav("Hello")


@pytest.mark.parametrize(("platform", "file"), [("linux", "libespeak-ng.so.1"), ("darwin", "libespeak-ng.dylib"), ("win32", "espeak-ng.dll")])
def test_espeak_is_found_where_audio_cpp_looks(platform: str, file: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host.sys, "platform", platform)
    monkeypatch.setattr(host, "_ESPEAK", {"linux": [tmp_path], "darwin": [tmp_path]})
    monkeypatch.setenv("PATH", str(tmp_path))
    assert not host.has_espeak()
    (tmp_path / file).write_bytes(b"")
    assert host.has_espeak()


# ---------------------------------------------------------------- speaking


async def test_reads_out_in_the_right_order_with_the_right_voices(voice: Voice, config: HarnessConfig, heard: list[float]) -> None:
    await get_engine(voice)
    have(voice, "kokoro")
    config.voice_person, config.voice_speed = "bm_george", 1.2
    events: list[dict[str, Any]] = []
    speech = voice.speak(events.append)
    for sentence in ("One.", "Two.", "नमस्ते।"):
        speech.add(sentence)
    speech.finish()
    await speech.heard()
    assert [e.get("text", e["type"]) for e in events] == ["One.", "Two.", "नमस्ते।", "quiet"]
    assert len(heard) == 3
    assert [(s["say"], s["voice"], s["language"], s["speed"], s["on"]) for s in asked(config, "say")] == [
        ("One.", "bm_george", "en-gb", 1.2, "vulkan"),
        ("Two.", "bm_george", "en-gb", 1.2, "vulkan"),
        ("नमस्ते।", "hm_omega", "hi", 1.2, "vulkan"),
    ]
    assert len(asked(config, "started")) == 1  # one program does it all
    speech = voice.speak(events.append, HowToSpeak(person="af_bella", speed=0.8))  # another voice, only to try it
    speech.add("Hi.")
    speech.finish()
    await speech.heard()
    assert asked(config, "say")[-1]["voice"] == "af_bella" and config.voice_person == "bm_george"


async def test_a_new_text_and_the_stop_button_end_the_old_one(voice: Voice, heard: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    await get_engine(voice)
    have(voice, "kokoro")

    async def endless(_wav: bytes) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(sound, "play", endless)
    first: list[dict[str, Any]] = []
    old = voice.speak(first.append)
    old.add("A long story.")
    await until(lambda: bool(first))
    second: list[dict[str, Any]] = []
    new = voice.speak(second.append)
    new.add("Something else.")
    await until(lambda: bool(second))
    assert old.over and first[-1] == {"type": "quiet"} and voice.speaking
    begun = time.monotonic()
    voice.be_quiet()
    await new.heard()
    assert time.monotonic() - begun < 0.5 and second[-1] == {"type": "quiet"} and not voice.speaking


async def test_the_processor_takes_over_when_the_graphics_chip_fails(voice: Voice, config: HarnessConfig) -> None:
    await get_engine(voice)
    have(voice, "kokoro")
    assert sound.seconds_of(await voice.wav("The chip fails here")) == pytest.approx(0.1)
    assert [s["on"] for s in asked(config, "say")] == ["vulkan", "cpu"]
    await voice.wav("And it stays there")
    assert asked(config, "say")[-1]["on"] == "cpu" and len(asked(config, "started")) == 2


@pytest.mark.parametrize(
    ("text", "problem"),
    [("crash now", "audio.cpp stopped: There is not enough memory"), ("refuse this", "audio.cpp could not do it: text is too strange")],
)
async def test_says_why_it_cannot_speak(voice: Voice, text: str, problem: str) -> None:
    await get_engine(voice)
    have(voice, "kokoro")
    events: list[dict[str, Any]] = []
    speech = voice.speak(events.append)
    speech.add(text)
    speech.finish()
    await speech.heard()
    assert [e["type"] for e in events] == ["failed", "quiet"] and problem in events[0]["message"]


async def test_without_a_voice_it_says_where_to_get_one(voice: Voice) -> None:
    with pytest.raises(VoiceError, match="Get one under Models, Voice"):
        await voice.wav("Hello")


async def test_an_engine_without_work_gives_its_memory_back(voice: Voice, monkeypatch: pytest.MonkeyPatch) -> None:
    await get_engine(voice)
    have(voice, "kokoro")
    await voice.wav("Hello")
    process = voice._running["audio.cpp"][1]
    monkeypatch.setattr(host, "_LOOK_S", 0.01)
    monkeypatch.setattr(host, "_QUIET_S", 0.05)
    voice.watch()
    await until(lambda: not process.running)
    assert await voice.wav("Hello again")  # and it comes back when it is needed


async def test_updates_by_itself_only_when_the_user_wants_that(voice: Voice, github: GitHub, config: HarnessConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    await get_engine(voice)
    audio(github, "v0.9.10")
    await voice.overview(refresh=True)
    monkeypatch.setattr(host, "_LOOK_S", 0.01)
    voice.watch()
    await asyncio.sleep(0.05)
    program = voice.engines.program("audio.cpp")
    assert program and program.release == "v0.9.9"
    config.engine_auto_update = True
    await until(lambda: (p := voice.engines.program("audio.cpp")) is not None and p.release == "v0.9.10")


# ---------------------------------------------------------------- listening


async def test_writes_down_what_was_said_after_the_pause(voice: Voice, monkeypatch: pytest.MonkeyPatch) -> None:
    await get_engine(voice)
    have(voice, "moonshine-tiny")
    events: list[dict[str, Any]] = []
    ear = Ear(voice, events.append, pause_ms=500)
    said = lambda: [(e["text"], e["final"]) for e in events if e["type"] == "heard"]
    ear.take(tone(0.5, 0.002) + tone(1, 0.2))
    await until(lambda: said() == [("Hello there.", False)])  # it writes along
    ear.take(tone(0.8, 0.002))
    await until(lambda: said()[-1] == ("Hello there.", True))
    monkeypatch.setattr(Voice, "speaking", True)
    count = len(events)
    ear.take(tone(1, 0.2) + tone(1, 0.002))  # its own voice from the loudspeaker
    await asyncio.sleep(0.05)
    assert len(events) == count
    ear.close()


@pytest.mark.parametrize("noise", ["[BLANK_AUDIO]", "(music)", " Thank you.", "♪ ♪", ""])
async def test_what_models_write_for_silence_is_not_sent(voice: Voice, monkeypatch: pytest.MonkeyPatch, noise: str) -> None:
    monkeypatch.setenv("VOICE_HEARD", noise)
    await get_engine(voice)
    have(voice, "moonshine-tiny")
    assert await voice.text_of(sound.wav_of(b"\0" * 3200)) == ""


# ---------------------------------------------------------------- the window


class Window:
    """One window of the app: it reads the events of its line, and sends what it wants."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self.events: list[dict[str, Any]] = []

    async def __aenter__(self) -> Window:
        self._reader = asyncio.create_task(self._read())
        await until(lambda: bool(self.events))
        return self

    async def __aexit__(self, *_: object) -> None:
        self._reader.cancel()
        await asyncio.wait({self._reader})

    async def _read(self) -> None:
        async with self._client.stream("POST", "/voice/line", timeout=None) as response:
            async for line in response.aiter_lines():
                if line:
                    self.events.append(json.loads(line))

    async def tell(self, *commands: dict[str, Any]) -> int:
        return (await self._client.post(f"/voice/line/{self.events[0]['id']}", json=list(commands))).status_code

    async def said(self) -> list[str]:
        """What it says until it is quiet."""
        begin = len(self.events)
        await until(lambda: any(e["type"] == "quiet" for e in self.events[begin:]))
        return [e["text"] for e in self.events[begin:] if e["type"] == "speaking"]


@pytest.fixture
async def app(config: HarnessConfig, github: GitHub, heard: list[float]) -> AsyncIterator[httpx.AsyncClient]:
    """The whole app behind a real server, because a line only ends there when the window goes away."""
    server = uvicorn.Server(uvicorn.Config(create_app(config, auth_token="secret"), host="127.0.0.1", port=0, log_level="error"))
    running = asyncio.create_task(server.serve())
    await until(lambda: server.started)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer secret"}) as client:
        yield client
    server.should_exit = True
    await running


async def test_the_line_to_the_window(app: httpx.AsyncClient, config: HarnessConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await app.post("/voice/line", headers={"Authorization": ""})).status_code == 401
    async with Window(app) as window:
        assert window.events[0] | {"id": ""} == {"type": "ready", "id": "", "speaks": False, "listens": False, "records": "window"}
    folder = config.voice_dir / "engines" / "audio.cpp" / "cpu-v0.9.9"
    folder.mkdir(parents=True)
    program = folder / "audiocpp_server"
    program.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{voice_engine.__file__}' \"$@\"\n")
    program.chmod(0o755)
    for model_id in ("kokoro", "moonshine-tiny"):
        model = catalog.find(model_id)
        assert model
        file = config.voice_dir / "models" / model.id / model.file
        file.parent.mkdir(parents=True)
        file.write_bytes(b"model")
    async with Window(app) as window:
        assert window.events[0]["speaks"] and window.events[0]["listens"]
        said = asyncio.create_task(window.said())
        await window.tell({"type": "say", "text": "It **works**. Look:\n```sh\nls\n```"})
        assert await said == ["It works.", "Look:", "The code is on the screen."]
        said = asyncio.create_task(window.said())
        await window.tell({"type": "answer", "text": "The first ", "first": True}, {"type": "answer", "text": "sentence. And the"})
        await window.tell({"type": "notice", "text": "I need your permission on the screen."}, {"type": "answer", "text": " second"}, {"type": "answer_end"})
        assert await said == ["The first sentence.", "I need your permission on the screen.", "And the second."]
        assert await window.tell({"type": "dance"}) == 422
        await window.tell({"type": "listen", "on": True})
        address = f"/voice/line/{window.events[0]['id']}/sound"
        await app.post(address, content=tone(0.5, 0.002) + tone(1, 0.2) + tone(2, 0.002))
        await until(lambda: any(e.get("final") for e in window.events))
        assert next(e for e in window.events if e.get("final"))["text"] == "Hello there."

        async def endless(_wav: bytes) -> None:
            await asyncio.sleep(60)

        monkeypatch.setattr(sound, "play", endless)
        await window.tell({"type": "say", "text": "A long story."})
        await until(lambda: window.events[-1]["type"] == "speaking")
        assert (await app.get("/voice")).json()["speaking"]
    for _ in range(100):  # the window is closed, so nobody wants to hear the rest
        if not (await app.get("/voice")).json()["speaking"]:
            break
        await asyncio.sleep(0.05)
    else:
        pytest.fail("It goes on speaking to nobody.")
    assert await window.tell({"type": "stop"}) == 404


async def test_a_voice_can_be_heard_before_it_is_saved(app: httpx.AsyncClient) -> None:
    refused = await app.post("/voice/try", json={"speaker": "kokoro", "person": "hf_alpha"})
    assert refused.status_code == 409 and "Get one under Models, Voice" in refused.json()["detail"]
    assert (await app.post("/voice/model", json={"id": "nothing"})).status_code == 409
    assert (await app.post("/voice/engine", json={"engine": "audio.cpp", "kind": "vulkan", "do": "back"})).status_code == 409


async def test_the_files_of_the_old_voice_are_deleted(voice: Voice, config: HarnessConfig) -> None:
    old = [config.voice_dir / name for name in ("runtime/lib", "vad", "models/sense_voice", "models/kokoro_en")]
    for folder in old:
        folder.mkdir(parents=True)
        (folder / "model.onnx").write_bytes(b"old")
    have(voice, "kokoro", "whisper-base")
    voice.watch()
    await until(lambda: not any(folder.exists() for folder in old))
    assert sorted(p.name for p in (config.voice_dir / "models").iterdir()) == ["kokoro", "whisper-base"]


def test_settings_of_the_old_voice_do_no_harm(tmp_path: Path) -> None:
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "settings.json").write_text(json.dumps({"voice_preset": "studio", "voice_silence_ms": 400, "voice_speed": 1.3}))
    config = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=folder)
    assert (config.voice_speaker, config.voice_pause_ms, config.voice_speed) == ("kokoro", 1200, 1.3)
    with TestClient(create_app(config)) as client:
        body = {"voice_person": "hf_alpha", "voice_pause_ms": 900, "voice_programs": {"whisper.cpp": "/x/whisper-server"}}
        assert client.patch("/settings", json=body).json() | body == client.get("/settings").json()
        assert client.patch("/settings", json={"voice_pause_ms": 10}).status_code == 422


# ---------------------------------------------------------------- the sound of the system


async def test_a_sound_is_played_to_its_end_or_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    played = tmp_path / "played.wav"
    script = tmp_path / "player"
    monkeypatch.setattr(sound, "player", lambda: [str(script)])

    def plays(line: str) -> None:
        script.write_text(f"#!/bin/sh\n{line}\n")
        script.chmod(0o755)

    wav = sound.wav_of(b"\1\0" * 1600)
    plays(f'cp "$1" "{played}"')
    await sound.play(wav)
    assert played.read_bytes() == wav
    plays("echo 'no sound card' >&2; exit 1")
    with pytest.raises(sound.SoundError, match="no sound card"):
        await sound.play(wav)
    plays("exec sleep 30")
    begun = time.monotonic()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await sound.play(wav)
    assert time.monotonic() - begun < 1.5


async def test_records_from_the_microphone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sound, "recorder", lambda: ["sh", "-c", "printf 0123456789; sleep 0.1; printf abcdef; sleep 30"])
    got = b""
    async for piece in sound.record():
        got += piece
        if got.endswith(b"f"):
            break
    assert got == b"0123456789abcdef"
    monkeypatch.setattr(sound, "recorder", lambda: ["sh", "-c", "echo 'Host is down' >&2"])
    with pytest.raises(sound.SoundError, match="cannot be used: Host is down"):
        async for _piece in sound.record():
            pass
