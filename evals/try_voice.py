"""Try voice with the real engines and models: one of them says a sentence, the others write it down.

Nothing is heard. It downloads about 550 MB into the folder it is given, and leaves them there.
The tests of the app use pretended engines, so this is for a new version of an engine, and for
systems that nobody here has: `gh workflow run voice.yml` does it on Windows, macOS and Linux.

Usage: python evals/try_voice.py <folder>
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from pathlib import Path

from harnass.config import HarnessConfig
from harnass.runtime.hardware import Hardware, detect
from harnass.runtime.hub import HubClient
from harnass.voice import catalog, sound
from harnass.voice.host import Voice, VoiceError, missing


SENTENCE = "The test fails because the list is empty."
MODELS = ("kokoro", "supertonic", "moonshine-tiny", "whisper-base")
_AT_MOST_S = 900


def words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", text.lower())


async def hardware() -> Hardware:
    return await asyncio.to_thread(detect)


async def ready(voice: Voice, model: catalog.VoiceModel) -> str:
    """Get a model and its engine. Returns what is in the way, empty when both are here."""
    await voice.get_model(model.id)
    async with asyncio.timeout(_AT_MOST_S):
        while True:
            getting = voice.getting.get(model.engine)
            download = next((d for d in voice.downloads.items() if d.option == model.id), None)
            if getting and getting.error:
                return getting.error
            if download and download.state == "failed":
                return download.error
            if voice.has(model) and voice.engines.program(model.engine) and not (getting and getting.running):
                return ""
            await asyncio.sleep(0.2)


async def main(folder: Path) -> int:
    config = HarnessConfig(workspace_root=folder, global_config_dir=folder)
    voice = Voice(config, HubClient(), hardware)
    wrong = 0
    try:
        print(f"This computer: {(await hardware()).summary()}")
        wav = b""
        for model in filter(None, map(catalog.find, MODELS)):
            if problem := missing(model):
                print(f"Left out: {model.name}: {problem}")
                continue
            if problem := await ready(voice, model):
                known = sys.platform == "darwin" and model.engine == "whisper.cpp"
                print(f"{'Left out' if known else 'WRONG'}: {model.name}: {problem}")
                wrong += not known
                continue
            program = voice.engines.program(model.engine)
            assert program
            with_what = f"{model.name} with {model.engine} {program.release} ({program.kind})"
            try:
                for turn in ("first time", "again"):
                    begun = time.monotonic()
                    if model.does == "speak":
                        wav = await voice.wav(SENTENCE)
                        result, good = f"{sound.seconds_of(wav):.1f} s of speech", 1.5 < sound.seconds_of(wav) < 6
                    else:
                        config.voice_listener = model.id
                        result = await voice.text_of(wav)
                        good = len(set(words(SENTENCE)) & set(words(result))) >= len(set(words(SENTENCE))) - 1
                    print(f"{'Good' if good else 'WRONG'}: {with_what}, {turn}: {result} in {time.monotonic() - begun:.1f} s")
                    wrong += not good
            except VoiceError as exc:
                print(f"WRONG: {with_what}: {exc}")
                wrong += 1
    finally:
        await voice.close()
    return wrong


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(min(1, asyncio.run(main(Path(sys.argv[1]).resolve()))))
