"""What is read out of an answer, who reads it, and how the sound of a microphone is cut."""

from __future__ import annotations

import array
import math

import pytest

from harnass.voice import catalog
from harnass.voice.sentences import CODE_HINT, FORMULA_HINT, TABLE_HINT, Sentences, sentences_of, spoken
from harnass.voice.sound import RATE, seconds_of, wav_of
from harnass.voice.utterances import Utterances


ANSWER = """## The fix

The test fails, e.g. when the list is **empty**. I check that first (see [the docs](https://example.com/a)):

```python
if not items:
    return 0
```

| test | result |
|---|---|
| a | ok |

1. Run `npm test`.
2. Open src/shop/cart/total_price.py and look at `add_item()`

$$
E = mc^2
$$

---
Done! 🎉 नमस्ते, सब ठीक है। और कुछ?"""

SAID = [
    "The fix.",
    "The test fails, e.g. when the list is empty.",
    "I check that first (see the docs):",
    CODE_HINT,
    TABLE_HINT,
    "Run npm test.",
    "Open total price.py and look at add item.",
    FORMULA_HINT,
    "Done!",
    "नमस्ते, सब ठीक है।",
    "और कुछ?",
]


def test_code_tables_and_formulas_are_not_read_out() -> None:
    assert sentences_of(ANSWER) == SAID


@pytest.mark.parametrize("size", [1, 3, 7, 40])
def test_an_answer_that_is_still_being_written_says_the_same(size: int) -> None:
    """Whatever the pieces are, no word is lost, said twice or changed."""
    cutter = Sentences()
    said = [s for i in range(0, len(ANSWER), size) for s in cutter.take(ANSWER[i : i + size])] + cutter.end()
    assert said == SAID


def test_the_first_words_come_before_the_sentence_is_complete() -> None:
    cutter = Sentences()
    assert cutter.take("Yes, that works, because the server restarts by itself, and then") != []
    assert Sentences().take("Yes, and") == []  # but not after two words


def test_a_very_long_sentence_is_made_in_pieces() -> None:
    text = "This is one long sentence, " * 9 + "and here it ends."
    pieces = sentences_of(text)
    assert len(pieces) > 1 and all(len(p) <= 140 for p in pieces)
    assert " ".join(pieces) == text


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("It is **bold**, _soft_ and `snake_case`", "It is bold, soft and snake case"),
        ("See https://example.com/very/long?x=1 now", "See a link now"),
        ("The price is $5 and $10.", "The price is $5 and $10."),
        ("So $x_1^2$ is small", "So a formula is small"),
        ("Go to A → B", "Go to A, B"),
        ("It says so [3], and ![a picture](x.png) shows it", "It says so, and shows it"),
        ("a < b and <br> c", "a < b and c"),
        ("5 * 3 * 2", "5 3 2"),
    ],
)
def test_markdown_is_not_read_out(written: str, read: str) -> None:
    assert spoken(written) == read


def test_hindi_gets_a_voice_that_knows_hindi() -> None:
    kokoro, supertonic = catalog.find("kokoro"), catalog.find("supertonic")
    assert kokoro and supertonic
    assert catalog.person_for(kokoro, "", "Hello there") == ("af_heart", "en-us")
    assert catalog.person_for(kokoro, "bm_george", "Hello there") == ("bm_george", "en-gb")
    assert catalog.person_for(kokoro, "af_bella", "नमस्ते, test ठीक है") == ("hf_alpha", "hi")
    assert catalog.person_for(kokoro, "am_michael", "नमस्ते") == ("hm_omega", "hi")  # a man stays a man
    assert catalog.person_for(kokoro, "af_heart", "你好吗") == ("zf_xiaobei", "zh")
    assert catalog.person_for(supertonic, "F1", "日本語です") == ("F1", "ja")
    assert catalog.person_for(kokoro, "af_heart", "Привет") == ("af_heart", "en-us")  # nobody here knows Russian
    assert catalog.person_for(supertonic, "M2", "नमस्ते") == ("M2", "hi")
    assert catalog.person_for(supertonic, "gone", "Hello") == ("F1", "en")
    assert catalog.language_of("def f(x): return 'नमस्ते'  # a long line of code in English letters") == ""


def test_every_model_in_the_catalog_is_complete() -> None:
    assert len({m.id for m in catalog.MODELS}) == len(catalog.MODELS)
    for model in catalog.MODELS:
        assert len(model.sha256) == 64 and len(model.revision) == 40 and model.size > 1_000_000
        assert bool(model.people) == (model.does == "speak")
        assert bool(model.family) == (model.engine == "audio.cpp")
    assert any(m.does == "speak" and not m.needs_espeak for m in catalog.MODELS)  # one that speaks everywhere


def tone(seconds: float, volume: float) -> bytes:
    count = int(seconds * RATE)
    return array.array("h", (int(volume * 32767 * math.sin(i * 0.2)) for i in range(count))).tobytes()


def test_the_sound_is_cut_at_the_pauses() -> None:
    ear = Utterances(pause_ms=600)
    room = tone(1, 0.002)
    sound = room + tone(1.5, 0.2) + tone(0.3, 0.002) + tone(0.5, 0.2) + tone(1, 0.002) + tone(0.08, 0.4) + tone(1, 0.002)
    said = [found for i in range(0, len(sound), 1234) for found in ear.take(sound[i : i + 1234])]
    assert len(said) == 1  # the short pause does not cut, and the knock is no speech
    assert 2.3 < seconds_of(wav_of(said[0])) < 3.4
    assert not ear.talking


def test_what_the_app_says_itself_is_forgotten() -> None:
    ear = Utterances(pause_ms=500)
    ear.take(tone(1, 0.002) + tone(1, 0.2))
    assert ear.talking and ear.so_far
    ear.forget()
    assert not ear.talking and ear.take(tone(1, 0.002)) == []


def test_silence_and_a_loud_fan_are_not_speech() -> None:
    assert Utterances().take(bytes(RATE * 4)) == []
    ear = Utterances(pause_ms=500)
    ear.take(tone(20, 0.02))  # a fan
    ear.forget()
    assert ear.take(tone(3, 0.02)) == [] and not ear.talking
