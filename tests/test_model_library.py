"""Tests for reading model files, finding models on disk and their thinking levels."""

import json
import struct
from pathlib import Path
from typing import Any

import pytest

from harnass.runtime.gguf import GgufError, read_header
from harnass.runtime.library import (
    ModelKind,
    ModelLibrary,
    default_model_folders,
    friendly_name,
    read_facts,
)
from harnass.runtime.thinking import read_thinking_control
from tests.fakes.models import chat_model, write_model


def _library(root: Path, tmp_path: Path) -> ModelLibrary:
    return ModelLibrary(lambda: [root], tmp_path / "cache" / "library.json")


def test_reads_the_facts_of_a_file(tmp_path: Path) -> None:
    path = write_model(tmp_path / "m.gguf", chat_model(**{"llama.rope.scale": 0.5, "x.flag": True}))
    header = read_header(path)
    assert header.architecture == "llama"
    assert header.model_value("context_length") == 32768
    assert header.model_value("rope.scale") == 0.5
    assert header.values["x.flag"] is True
    assert header.values["tokenizer.ggml.tokens"] is None  # too long to keep
    sampling = {"general.sampling.temp": 0.6, "general.sampling.top_k": 20, "general.sampling.top_p": 7}
    assert read_facts(read_header(write_model(tmp_path / "s.gguf", chat_model(**sampling)))).suggested.given() == {}
    del sampling["general.sampling.top_p"]
    facts = read_facts(read_header(write_model(tmp_path / "s.gguf", chat_model(**sampling))))
    assert facts.suggested.given() == {"temperature": 0.6, "top_k": 20}
    same_words = write_model(tmp_path / "n.gguf", chat_model(**{"general.size_label": "70B"}))
    assert read_header(same_words).tokenizer_id == header.tokenizer_id != ""


@pytest.mark.parametrize(
    "content", [b"", b"PK\x03\x04 not a model", b"GGUF" + struct.pack("<IQQ", 3, 0, 5) + b"\xff" * 40]
)
def test_a_damaged_file_is_reported_and_does_not_stop_the_scan(tmp_path: Path, content: bytes) -> None:
    root = tmp_path / "models"
    write_model(root / "maker" / "Good-GGUF" / "Good-Q4_K_M.gguf", chat_model())
    (root / "maker" / "Bad-GGUF").mkdir()
    bad = root / "maker" / "Bad-GGUF" / "Bad-Q4_K_M.gguf"
    bad.write_bytes(content)
    with pytest.raises(GgufError):
        read_header(bad)
    problems = {m.name: bool(m.problem) for m in _library(root, tmp_path).scan()}
    assert problems == {"Bad": True, "Good": False}


def test_joins_split_files_and_pairs_the_vision_file(tmp_path: Path) -> None:
    folder = tmp_path / "models" / "maker" / "Big-Model-35B-A3B-GGUF"
    write_model(folder / "Big-Model-35B-A3B-Q4_K_S-00001-of-00002.gguf", chat_model())
    (folder / "Big-Model-35B-A3B-Q4_K_S-00002-of-00002.gguf").write_bytes(b"x" * 5000)
    write_model(folder / "mmproj-F32.gguf", {"general.architecture": "clip"})
    write_model(folder / "mmproj-F16.gguf", {"general.architecture": "clip"})
    [model] = _library(tmp_path / "models", tmp_path).scan()
    assert (model.id, model.name) == ("maker/big-model-35b-a3b", "Big Model 35B")
    assert (model.publisher, model.quantization) == ("maker", "Q4_K_S")
    assert model.size_bytes > 5000
    assert Path(model.vision_path or "").name == "mmproj-F16.gguf"
    assert (model.tools, model.context_length, model.layers) == (True, 32768, 24)

    (folder / "Big-Model-35B-A3B-Q4_K_S-00002-of-00002.gguf").unlink()
    [model] = _library(tmp_path / "models", tmp_path).scan()
    assert model.problem == "1 of 2 files are missing."


def test_names_stay_unique_and_readable(tmp_path: Path) -> None:
    root = tmp_path / "models"
    write_model(root / "maker" / "Tiny-GGUF" / "Tiny-Q4_K_M.gguf", chat_model())
    write_model(root / "maker" / "Tiny-GGUF" / "Tiny-Q8_0.gguf", chat_model())
    write_model(root / "loose-one.gguf", chat_model())
    write_model(root / "mixed" / "Alpha-7B-Q4_0.gguf", chat_model())
    write_model(root / "mixed" / "Beta-3B.gguf", chat_model())
    write_model(
        root / "models--org--Repo-GGUF" / "snapshots" / "abc" / "Repo-F16.gguf", chat_model()
    )
    library = _library(root, tmp_path)
    assert {m.id for m in library.scan()} == {
        "maker/tiny@q4_k_m", "maker/tiny@q8_0", "loose-one", "alpha-7b", "beta-3b", "org/repo",
    }
    found = library.find("Maker/Tiny")
    assert found is not None and found.id.startswith("maker/tiny@")
    assert library.find("maker/unknown") is None
    assert friendly_name("google-gemma-4-26b-a4b-it-qat") == "Google Gemma 4 26B"


def test_sorts_models_by_what_they_are_for(tmp_path: Path) -> None:
    root = tmp_path / "models"
    no_template = {k: v for k, v in chat_model().items() if k != "tokenizer.chat_template"}
    write_model(root / "chat.gguf", chat_model())
    write_model(root / "embed.gguf", {**no_template, "general.architecture": "nomic-bert"})
    write_model(root / "pooled.gguf", {**no_template, "llama.pooling_type": 1})
    write_model(root / "decide.gguf", chat_model(**{"llama.decision.type": "score"}))
    write_model(root / "guess.gguf", {**no_template, "general.architecture": "dflash"})
    assert {m.id: m.kind for m in _library(root, tmp_path).scan()} == {
        "chat": ModelKind.CHAT,
        "embed": ModelKind.EMBEDDING,
        "pooled": ModelKind.EMBEDDING,
        "decide": ModelKind.DECISION,
        "guess": ModelKind.DRAFTER,
    }


def test_a_file_is_only_read_again_when_it_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "models"
    path = write_model(root / "one.gguf", chat_model())
    _library(root, tmp_path).scan()

    reads: list[Path] = []

    def counting(file: Path) -> Any:
        reads.append(file)
        return read_header(file)

    monkeypatch.setattr("harnass.runtime.library.read_header", counting)
    [model] = _library(root, tmp_path).scan()
    assert (reads, model.context_length) == ([], 32768)
    write_model(path, chat_model(**{"llama.context_length": 8192}), padding=1)
    [model] = _library(root, tmp_path).scan()
    assert (reads, model.context_length) == ([path], 8192)

    (tmp_path / "cache" / "library.json").write_text("{broken", encoding="utf-8")
    assert len(_library(root, tmp_path).scan()) == 1


def test_finds_the_folder_of_lm_studio(tmp_path: Path) -> None:
    assert default_model_folders(tmp_path) == []
    (tmp_path / ".lmstudio" / "models").mkdir(parents=True)
    (tmp_path / "big-disk").mkdir()
    settings = tmp_path / ".lmstudio" / "settings.json"
    settings.write_text(json.dumps({"downloadsFolder": str(tmp_path / "big-disk")}), encoding="utf-8")
    assert default_model_folders(tmp_path) == [tmp_path / "big-disk", tmp_path / ".lmstudio" / "models"]
    settings.write_text("[]", encoding="utf-8")
    assert default_model_folders(tmp_path) == [tmp_path / ".lmstudio" / "models"]


# Short templates with the habits of real ones
_ASK = "{{ messages[-1].content }}"
_SWITCH = _ASK + "{% if enable_thinking is defined and not enable_thinking %}<think></think>{% endif %}"
_STRICT = (
    _ASK + "{% set e = reasoning_effort | default('xhigh') %}{% if e == 'high' %}{% set e = 'xhigh' %}"
    "{% endif %}{% if e not in ['low', 'medium', 'xhigh'] %}{{ raise_exception('no ' ~ e) }}{% endif %}[{{ e }}]"
)
_MAPPED = (
    _ASK + "{% set map = {'none': 0, 'low': 2, 'high': 9, 'max': 9} %}"
    "{% set e = reasoning_effort | default('high') %}{% if e not in map %}{{ raise_exception('x') }}{% endif %}"
    "[{{ map[e] }}]"
)


@pytest.mark.parametrize(
    ("template", "levels", "default"),
    [
        (_ASK, [], ""),
        ("{% broken", [], ""),
        ("", [], ""),
        (_SWITCH, ["off", "on"], "on"),
        # "high" is only another word for "xhigh" here
        (_STRICT, ["low", "medium", "xhigh"], "xhigh"),
        (_MAPPED, ["off", "low", "max"], "max"),
        # Repeats any word, so only the usual ones are offered
        (_ASK + "Effort: {{ reasoning_effort | default('medium') }}", ["low", "medium", "high"], "medium"),
    ],
)
def test_reads_thinking_levels_from_the_template(
    template: str, levels: list[str], default: str
) -> None:
    control = read_thinking_control(template)
    assert (list(control.levels), control.default) == (levels, default)


def test_knows_what_to_send_for_each_level() -> None:
    assert read_thinking_control(_SWITCH).levels["off"] == {"enable_thinking": False}
    assert read_thinking_control(_MAPPED).levels["off"] == {"reasoning_effort": "none"}
    both = read_thinking_control(_SWITCH + _STRICT)
    assert both.levels["low"] == {"reasoning_effort": "low", "enable_thinking": True}


def test_starts_with_little_thinking() -> None:
    assert read_thinking_control(_SWITCH).quick == "off"
    assert read_thinking_control(_STRICT).quick == "low"
    assert read_thinking_control(_ASK).quick == ""


def test_notices_when_earlier_thinking_can_be_kept() -> None:
    keep = (
        "{% for m in messages %}{% if m.reasoning_content and preserve_thinking and m.tool_calls %}"
        "{{ m.reasoning_content }}{% endif %}{{ m.content }}{% endfor %}"
    )
    assert read_thinking_control(keep).can_keep
    assert not read_thinking_control(_SWITCH).can_keep


def test_a_template_cannot_reach_the_computer() -> None:
    attack = "{{ ''.__class__.__mro__[1].__subclasses__() }}" + _SWITCH
    assert read_thinking_control(attack).levels == {}


def test_a_file_that_only_guesses_ahead_is_a_helper(tmp_path: Path) -> None:
    folder = tmp_path / "models" / "maker" / "Big-35B-A3B-GGUF"
    write_model(folder / "Big-35B-A3B-UD-Q4_K_XL.gguf", chat_model(**{"llama.nextn_predict_layers": 1}))
    write_model(folder / "Big-35B-A3B-MTP-Q8_0.gguf", chat_model())  # a whole model with these layers built in
    write_model(folder / "mtp-Big-35B-A3B-Q4_0.gguf", chat_model())
    write_model(folder / "dflash-Big-35B-A3B-NVFP4.gguf", {"general.architecture": "dflash"})
    found = [(m.name, m.quantization, m.kind) for m in _library(tmp_path / "models", tmp_path).scan()]
    assert sorted(found) == [
        ("Big 35B", "Q8_0", ModelKind.CHAT),
        ("Big 35B", "UD-Q4_K_XL", ModelKind.CHAT),
        ("DFlash Big 35B", "NVFP4", ModelKind.DRAFTER),
        ("MTP Big 35B", "Q4_0", ModelKind.DRAFTER),
    ]
