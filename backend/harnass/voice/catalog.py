"""The voices and listening models that the app knows, each with the exact file it was tried with."""

from __future__ import annotations

import unicodedata
from typing import Literal

from pydantic import BaseModel


EngineName = Literal["audio.cpp", "whisper.cpp"]
Does = Literal["speak", "listen"]

_AUDIO = ("audio-cpp/audio.cpp-gguf", "b0cc520b36ebcf0434a97184224a670677379895")
_WHISPER = ("ggerganov/whisper.cpp", "5359861c739e955e79d9a303bcbc70fb988958b1")


class Person(BaseModel):
    """One of the voices inside a model."""

    id: str
    name: str
    language: str  # as the user reads it
    code: str = ""  # as the engine wants it


class VoiceModel(BaseModel):
    """One model for speaking or listening."""

    id: str
    engine: EngineName
    does: Does
    name: str
    about: str
    languages: str
    repo: str
    revision: str
    path: str
    size: int
    sha256: str
    family: str = ""  # how audio.cpp calls this kind of model
    people: list[Person] = []
    needs_espeak: bool = False  # it turns letters into sounds with eSpeak NG, which has to be on the computer

    @property
    def file(self) -> str:
        return self.path.rpartition("/")[2]


# Its Japanese voices need a dictionary that is not in the file
_KOKORO: tuple[tuple[str, str, str, str], ...] = (
    ("a", "English (US)", "en-us", "f:heart bella nicole sarah nova sky alloy aoede jessica kore river "
     "m:michael fenrir puck adam echo eric liam onyx santa"),
    ("b", "English (UK)", "en-gb", "f:emma alice isabella lily m:george fable daniel lewis"),
    ("h", "Hindi", "hi", "f:alpha beta m:omega psi"),
    ("e", "Spanish", "es", "f:dora m:alex santa"),
    ("f", "French", "fr", "f:siwis"),
    ("i", "Italian", "it", "f:sara m:nicola"),
    ("p", "Portuguese (Brazil)", "pt-br", "f:dora m:alex santa"),
    ("z", "Chinese", "zh", "f:xiaobei xiaoni xiaoxiao xiaoyi m:yunjian yunxi yunxia yunyang"),
)  # fmt: skip


def _kokoro_people() -> list[Person]:
    people = []
    for letter, language, code, names in _KOKORO:
        kind = ""
        for word in names.split():
            if word[1:2] == ":":
                kind, word = word[0], word[2:]
            sex = "woman" if kind == "f" else "man"
            people.append(
                Person(id=f"{letter}{kind}_{word}", name=f"{word.capitalize()}, {sex}", language=language, code=code)
            )
    return people


_SUPERTONIC_PEOPLE = [
    Person(id=f"{letter}{n}", name=f"{sex} {n}", language="Speaks all 31 languages")
    for letter, sex in (("F", "Woman"), ("M", "Man"))
    for n in range(1, 6)
]

MODELS: tuple[VoiceModel, ...] = (
    VoiceModel(
        id="kokoro", engine="audio.cpp", does="speak", family="kokoro_tts", name="Kokoro 82M",
        about="Sounds natural. The best choice for English and Hindi.", needs_espeak=True,
        languages="English, Hindi and 5 more", repo=_AUDIO[0], revision=_AUDIO[1],
        path="Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf", size=189550976,
        sha256="9a4ca6176460cdc8c7845b804c0bbe85a4791ee3ffff568a3fdadbb708c63f47", people=_kokoro_people(),
    ),
    VoiceModel(
        id="supertonic", engine="audio.cpp", does="speak", family="supertonic", name="Supertonic 3",
        about="Clear and quick, also without a graphics chip. Each voice speaks every language.",
        languages="31 languages, with English and Hindi", repo=_AUDIO[0], revision=_AUDIO[1],
        path="Supertonic-3-GGUF/supertonic-3-q8_0.gguf", size=193181124,
        sha256="9afe45ae82a5ffa0a4f0ec4d375ad280a7a2c126e8e1d0699d90514eabc7b918", people=_SUPERTONIC_PEOPLE,
    ),
    VoiceModel(
        id="moonshine-tiny", engine="audio.cpp", does="listen", family="moonshine_asr", name="Moonshine Tiny",
        about="Understands English almost at once. Your words appear while you speak.",
        languages="English", repo=_AUDIO[0], revision=_AUDIO[1],
        path="Moonshine-Streaming-GGUF/moonshine-streaming-tiny-q8_0.gguf", size=60409088,
        sha256="0f795f14924dbfe40d2ee0e220382c9b23cd9e89064c6ffb97e236d81f1d7020",
    ),
    VoiceModel(
        id="whisper-tiny", engine="whisper.cpp", does="listen", name="Whisper Tiny",
        about="The smallest Whisper, for slow computers. It mishears more often.",
        languages="99 languages", repo=_WHISPER[0], revision=_WHISPER[1],
        path="ggml-tiny-q5_1.bin", size=32152673,
        sha256="818710568da3ca15689e31a743197b520007872ff9576237bda97bd1b469c3d7",
    ),
    VoiceModel(
        id="whisper-base", engine="whisper.cpp", does="listen", name="Whisper Base",
        about="Good English, and quick enough to talk with on most computers.",
        languages="99 languages", repo=_WHISPER[0], revision=_WHISPER[1],
        path="ggml-base-q5_1.bin", size=59707625,
        sha256="422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898",
    ),
    VoiceModel(
        id="whisper-small", engine="whisper.cpp", does="listen", name="Whisper Small",
        about="Better in Hindi and other languages. On a laptop, each sentence takes several seconds.",
        languages="99 languages", repo=_WHISPER[0], revision=_WHISPER[1],
        path="ggml-small-q5_1.bin", size=190085487,
        sha256="ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb",
    ),
    VoiceModel(
        id="whisper-turbo", engine="whisper.cpp", does="listen", name="Whisper Large Turbo",
        about="Understands best. Only for a strong processor, or a whisper.cpp that uses the graphics chip.",
        languages="99 languages", repo=_WHISPER[0], revision=_WHISPER[1],
        path="ggml-large-v3-turbo-q5_0.bin", size=574041195,
        sha256="394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2",
    ),
)  # fmt: skip

# A script that belongs to one language, more or less
_SCRIPTS = {
    "DEVANAGARI": "hi", "ARABIC": "ar", "CYRILLIC": "ru", "GREEK": "el", "HANGUL": "ko",
    "HIRAGANA": "ja", "KATAKANA": "ja", "CJK": "zh",
}  # fmt: skip


def find(model_id: str) -> VoiceModel | None:
    return next((m for m in MODELS if m.id == model_id), None)


def language_of(text: str) -> str:
    """Tell the language from the letters, empty for the Latin ones, which many languages share."""
    counts: dict[str, int] = {}
    letters = 0
    for char in text:
        if char.isalpha():
            letters += 1
            script = unicodedata.name(char, "").split(" ")[0]
            if code := _SCRIPTS.get(script):
                counts[code] = counts.get(code, 0) + 1
    if counts.get("ja"):  # Japanese also uses the Chinese signs
        counts["ja"] += counts.pop("zh", 0)
    code, count = max(counts.items(), key=lambda item: item[1], default=("", 0))
    return code if count * 3 > letters else ""


def person_for(model: VoiceModel, chosen: str, text: str) -> tuple[str, str]:
    """Return which voice reads a text, and in which language: Hindi letters need a voice that knows Hindi."""
    person = next((p for p in model.people if p.id == chosen), model.people[0])
    code = language_of(text)
    if not person.code:  # one voice for all languages
        return person.id, code or "en"
    if code and not person.code.startswith(code):
        same_sex = [p for p in model.people if p.code.startswith(code) and p.id[1:2] == person.id[1:2]]
        other = same_sex or [p for p in model.people if p.code.startswith(code)]
        if other:
            person = other[0]
    return person.id, person.code
