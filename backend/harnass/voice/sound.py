"""Play and record sound with what the system itself brings along.

The window of the app cannot be used for this: on Linux, the engine inside the installed app finds no
sound plugins that fit it. So the app plays and records by itself. On Windows and macOS, recording is
done by the window, because these systems have no program for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import shutil
import sys
import tempfile
import wave
from collections.abc import AsyncIterator
from pathlib import Path


RATE = 16_000  # of everything the listening models get
_BYTES_A_SECOND = RATE * 2
_PLAYERS = (("pw-play",), ("paplay",), ("aplay", "-q"), ("ffplay", "-nodisp", "-autoexit", "-loglevel", "error"))
_RECORDERS = (
    ("pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "-"),
    ("parec", "--raw", "--rate=16000", "--channels=1", "--format=s16le", "--latency-msec=40"),
    ("arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "1"),
)


class SoundError(RuntimeError):
    """The sound of this computer cannot be used. The text is written for the user."""


def player() -> list[str] | None:
    """The program that plays a file. On Windows, Python does it by itself, so the list is empty."""
    if sys.platform == "win32":
        return []
    names = (("afplay",),) if sys.platform == "darwin" else _PLAYERS
    return next(([found, *rest] for name, *rest in names if (found := shutil.which(name))), None)


def recorder() -> list[str] | None:
    """The program that records from the microphone, where the app can do it by itself."""
    if not sys.platform.startswith("linux"):
        return None
    return next(([found, *rest] for name, *rest in _RECORDERS if (found := shutil.which(name))), None)


def seconds_of(sound: bytes) -> float:
    """How long a WAV file is."""
    with wave.open(io.BytesIO(sound)) as file:
        return file.getnframes() / max(1, file.getframerate())


def wav_of(pcm: bytes, rate: int = RATE) -> bytes:
    """Put 16 bit sound with one channel into a WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(pcm)
    return out.getvalue()


async def play(sound: bytes) -> None:
    """Play a WAV file to its end. When this is cancelled, the sound stops at once."""
    command = player()
    if command is None:
        raise SoundError("No program that plays sound was found. On Ubuntu, install pipewire-bin or alsa-utils.")
    with tempfile.TemporaryDirectory(prefix="harnass-voice-") as folder:  # only this user can look into it
        file = Path(folder) / "speech.wav"
        await asyncio.to_thread(file.write_bytes, sound)
        if sys.platform == "win32":
            await _play_on_windows(file, seconds_of(sound))
            return
        process = await asyncio.create_subprocess_exec(
            *command, str(file), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        try:
            _, said = await process.communicate()
        finally:
            await _end(process)
        if process.returncode:
            reason = said.decode("utf-8", "replace").strip().splitlines()
            raise SoundError(f"The sound could not be played: {reason[-1] if reason else 'no sound device answered'}")


async def _play_on_windows(file: Path, seconds: float) -> None:
    import winsound  # type: ignore[import-not-found,unused-ignore]

    try:
        winsound.PlaySound(str(file), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)  # type: ignore[attr-defined]
    except RuntimeError as exc:
        raise SoundError("The sound could not be played. Is a loudspeaker or headphones connected?") from exc
    try:
        await asyncio.sleep(seconds + 0.05)
    finally:
        winsound.PlaySound(None, 0)  # type: ignore[attr-defined]  # also closes the file, so it can be deleted


async def record() -> AsyncIterator[bytes]:
    """Return what the microphone hears, piece by piece, until the loop over it ends."""
    command = recorder()
    if command is None:
        raise SoundError("No program that records sound was found. On Ubuntu, install pipewire-bin or alsa-utils.")
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    assert process.stdout is not None and process.stderr is not None
    heard = 0
    try:
        while piece := await process.stdout.read(_BYTES_A_SECOND // 25):
            heard += len(piece)
            yield piece
        said = (await process.stderr.read()).decode("utf-8", "replace").strip().splitlines()
        raise SoundError(
            "The microphone was disconnected."
            if heard
            else f"The microphone cannot be used: {said[-1] if said else 'the system gave no reason'}"
        )
    finally:
        await _end(process)


async def _end(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(asyncio.shield(process.wait()), 1)
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            process.kill()
