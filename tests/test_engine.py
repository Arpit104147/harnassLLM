"""Tests for the built-in engine, with a stand-in for llama-server that starts in no time."""

import asyncio
import json
import os
import signal
import sys
import textwrap
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo
from harnass.providers.base import ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.providers.llamacpp import LlamaCppAdapter
from harnass.providers.openai_compat import OpenAICompatAdapter
from harnass.runtime.engines import (
    Engine,
    EngineError,
    EngineRegistry,
    read_help,
)
from harnass.runtime.engram import GuessSwitch, repeated_share
from harnass.runtime.library import LibraryModel
from harnass.runtime.load_settings import (
    LoadSettings,
    ModelSettings,
    SettingsProblem,
    SettingsStore,
    parse_arguments,
    plan_launch,
)
from harnass.runtime.manager import EngineManager, read_memory_table
from harnass.runtime.process import EngineProcess, explain_failure
from harnass.runtime.system import Memory
from harnass.runtime.tuning import ways_to_run
from harnass.server import create_app
from tests.fakes import llama_server
from tests.fakes.models import chat_model, write_model


FAKE = Path(llama_server.__file__)
_THINK = "{% if enable_thinking is defined and not enable_thinking %}quiet{% endif %}"


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state != "Z"


@pytest.fixture
def engine() -> Engine:
    """An engine that knows the flags of the stand-in."""
    flags, kinds, auto_ram = read_help(llama_server.HELP)
    return Engine(
        path=str(FAKE), name="fake", source="custom", flags=flags, speculation_kinds=kinds, auto_cache_ram=auto_ram
    )


@pytest.fixture
def model() -> LibraryModel:
    """A model with experts and layers that guess ahead."""
    return LibraryModel(
        id="maker/tiny", key="maker/Tiny-GGUF/Tiny-Q4", name="Tiny", publisher="maker", quantization="Q4",
        path="/models/tiny.gguf", size_bytes=10, modified_at="", architecture="llama", context_length=32768,
        experts=8, experts_used=2, mtp=True, tokenizer_id="abc",
    )  # fmt: skip


@pytest.fixture
def config(tmp_path: Path) -> HarnessConfig:
    """Settings that use the stand-in and a folder with three small models."""
    folder = tmp_path / "models" / "maker"
    for name in ("Tiny", "Other", "slow-load", "crash-on-load", "crash-on-ask"):
        facts = chat_model(**{"tokenizer.chat_template": "{{ messages[-1].content }}" + _THINK})
        write_model(folder / f"{name}-GGUF" / f"{name}-Q4_0.gguf", facts)
    return HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "config",
        model_folders=[str(tmp_path / "models")],
        custom_engines=[str(FAKE)],
        default_engine=str(FAKE),
    )


@pytest.fixture
async def manager(config: HarnessConfig, tmp_path: Path) -> AsyncIterator[EngineManager]:
    """A manager that is always closed, and leaves no engine behind."""
    made = EngineManager(config, home=tmp_path)
    try:
        yield made
    finally:
        process = made.process
        await made.close()
        assert process is None or not process.running


# ---------------------------------------------------------------- settings and flags


def test_reads_flags_and_their_short_names() -> None:
    flags, kinds, auto_ram = read_help(llama_server.HELP)
    assert {k: flags[k] for k in ("-ngl", "--gpu-layers", "-c", "-np", "-md", "-lcd")} == {
        "-ngl": "--n-gpu-layers",
        "--gpu-layers": "--n-gpu-layers",
        "-c": "--ctx-size",
        "-np": "--parallel",
        "-md": "--spec-draft-model",
        "-lcd": "--lookup-cache-dynamic",
    }
    # The two halves of a pair mean opposite things
    assert (flags["-kvo"], flags["-nkvo"]) == ("--kv-offload", "--no-kv-offload")
    assert "ngram-cache" in kinds and auto_ram


def _arguments(model: LibraryModel, engine: Engine, tmp_path: Path, **settings: Any) -> dict[str, str]:
    plan = plan_launch(model, LoadSettings(**settings), engine, data_dir=tmp_path)
    return {a.flag: a.value for a in plan.arguments}


@pytest.mark.parametrize(
    ("settings", "flag", "value"),
    [
        ({"api_name": "mine"}, "--alias", "mine"),
        ({"unload_after_minutes": 5}, "--sleep-idle-seconds", "300"),
        ({"unload_after_minutes": None}, "--sleep-idle-seconds", None),
        ({"context_length": 8192}, "--ctx-size", "8192"),
        ({"gpu_layers": 20}, "--n-gpu-layers", "20"),
        ({"gpu_layers": "all"}, "--n-gpu-layers", "all"),
        ({"cpu_threads": 4}, "--threads", "4"),
        ({"batch_size": 1024}, "--batch-size", "1024"),
        ({"ubatch_size": 256}, "--ubatch-size", "256"),
        ({"parallel": 3}, "--parallel", "3"),
        ({"unified_cache": True}, "--kv-unified", ""),
        ({"unified_cache": False}, "--no-kv-unified", ""),
        ({"context_checkpoints": 8}, "--ctx-checkpoints", "8"),
        ({"thinking_budget": 0}, "--reasoning-budget", "0"),
        ({"thinking_budget_message": "Enough."}, "--reasoning-budget-message", "Enough."),
        ({"rope_base": 10000.0}, "--rope-freq-base", "10000.0"),
        ({"rope_scale": 0.5}, "--rope-freq-scale", "0.5"),
        ({"cache_on_gpu": False}, "--no-kv-offload", ""),
        ({"load_mode": "mmap+mlock"}, "--load-mode", "mmap+mlock"),
        ({"lazy_mode": "on"}, "--lazy-mode", "on"),
        ({"seed": 7}, "--seed", "7"),
        ({"experts_used": 4}, "--override-kv", "llama.expert_used_count=int:4"),
        ({"cpu_expert_layers": 3}, "--n-cpu-moe", "3"),
        ({"expert_cache_mib": 512}, "--moe-cache-mib", "512"),
        ({"flash_attention": "on"}, "--flash-attn", "on"),
        ({"cache_type_k": "q8_0"}, "--cache-type-k", "q8_0"),
        ({"cache_type_v": "q4_0"}, "--cache-type-v", "q4_0"),
        ({"speculation": "mtp+ngram"}, "--spec-type", "draft-mtp,ngram-mod"),
        ({"speculation": "auto"}, "--spec-type", "draft-mtp"),
        ({"speculation": "engram"}, "--spec-type", "ngram-mod,ngram-cache"),
        ({"speculation": "off"}, "--spec-type", None),
        ({"draft_model": "x", "speculation": "off"}, "--spec-draft-model", None),
    ],
)
def test_every_setting_reaches_the_engine(
    model: LibraryModel, engine: Engine, tmp_path: Path, settings: dict[str, Any], flag: str, value: str | None
) -> None:
    everything = engine.model_copy(
        update={
            "flags": engine.flags
            | {
                name: name
                for name in (
                    "--kv-unified", "--no-kv-unified", "--ctx-checkpoints", "--reasoning-budget",
                    "--reasoning-budget-message", "--rope-freq-base", "--rope-freq-scale", "--n-cpu-moe",
                    "--moe-cache-mib",
                )
            }
        }
    )  # fmt: skip
    assert _arguments(model, everything, tmp_path, **settings).get(flag) == value


def test_standard_settings_are_safe_for_a_laptop(model: LibraryModel, engine: Engine, tmp_path: Path) -> None:
    standard = _arguments(model, engine, tmp_path)
    assert standard["--model"] == "/models/tiny.gguf"
    assert (standard["--ctx-size"], standard["--parallel"], standard["--n-gpu-layers"]) == ("16384", "1", "auto")
    # Default `auto` uses MTP when available and stays off on non-MTP models (never silently enables n-gram)
    assert standard["--spec-type"] == "draft-mtp"
    assert "--lookup-cache-dynamic" not in standard
    no_mtp = model.model_copy(update={"mtp": False})
    no_mtp_args = _arguments(no_mtp, engine, tmp_path)
    assert "--spec-type" not in no_mtp_args and "--lookup-cache-dynamic" not in no_mtp_args
    engram_args = _arguments(no_mtp, engine, tmp_path, speculation="engram")
    assert engram_args["--spec-type"] == "ngram-mod,ngram-cache"
    assert engram_args["--lookup-cache-dynamic"].endswith("engram/abc.bin")
    small = model.model_copy(update={"context_length": 4096})
    assert _arguments(small, engine, tmp_path)["--ctx-size"] == "4096"


def test_arguments_by_hand_replace_add_and_remove(model: LibraryModel, engine: Engine, tmp_path: Path) -> None:
    by_hand = [
        {"flag": "-ngl", "value": "30"},
        {"flag": "--no-mmap"},
        {"flag": "--jinja", "enabled": False},
        {"flag": "--from-the-future", "value": "1"},
    ]
    plan = plan_launch(model, LoadSettings(arguments=by_hand), engine, data_dir=tmp_path)
    line = plan.command_line()
    assert line.count("--n-gpu-layers") == 1 and line[line.index("--n-gpu-layers") + 1] == "30"
    assert "--no-mmap" in line and "--jinja" not in line
    assert plan.unknown == ["--from-the-future"]
    for flag in ("--port", "--host", "--api-key", "-m"):
        with pytest.raises(SettingsProblem, match="sets .* itself"):
            plan_launch(model, LoadSettings(arguments=[{"flag": flag, "value": "x"}]), engine, data_dir=tmp_path)


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({"experts_used": 9}, "only 8 experts"),
        ({"speculation": "draft"}, "Choose the model"),
        ({"speculation": "dflash", "draft_model": "x"}, "cannot use draft-dflash"),
    ],
)
def test_impossible_settings_are_explained(
    model: LibraryModel, engine: Engine, tmp_path: Path, settings: dict[str, Any], reason: str
) -> None:
    with pytest.raises(SettingsProblem, match=reason):
        plan_launch(
            model, LoadSettings(**settings), engine, data_dir=tmp_path, draft_path=settings.get("draft_model", "")
        )


def test_an_old_engine_still_loads_with_the_standard_settings(
    model: LibraryModel, engine: Engine, tmp_path: Path
) -> None:
    old = engine.model_copy(update={"speculation_kinds": []})
    assert "--spec-type" not in _arguments(model, old, tmp_path)


def test_reads_a_pasted_command_line(engine: Engine) -> None:
    text = "./llama-server -m x.gguf --port 9 -ngl 99 \\\n  --cache-ram=-1 --no-mmap --override-kv 'a.b=str:x y'"
    assert [(a.flag, a.value) for a in parse_arguments(text, engine)] == [
        ("--n-gpu-layers", "99"),
        ("--cache-ram", "-1"),
        ("--no-mmap", ""),
        ("--override-kv", "a.b=str:x y"),
    ]
    with pytest.raises(SettingsProblem, match="open quote"):
        parse_arguments("--alias 'x", engine)


def test_remembers_only_what_was_changed(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "deep" / "settings.json")
    store.save("a", ModelSettings(load=LoadSettings(context_length=8192)))
    store.save("b", ModelSettings())
    saved = json.loads((tmp_path / "deep" / "settings.json").read_text())
    assert saved == {"a": {"load": {"context_length": 8192}}}
    assert store.changed_models() == {"a"}
    assert store.get("a").load.context_length == 8192
    (tmp_path / "deep" / "settings.json").write_text('{"a": {"load": {"context_length": "lots"}}}')
    assert store.get("a") == ModelSettings()


def test_estimates_how_much_of_an_answer_repeats() -> None:
    code = Path(llama_server.__file__).read_text()
    assert repeated_share(code, code.replace("LOADED", "READY")) > 0.7
    assert repeated_share(code, "Once upon a time a keeper found a letter in an old boat by the sea.") == 0
    assert repeated_share("", "") == 0


def test_learns_per_chat_when_guessing_pays_off() -> None:
    switch = GuessSwitch()
    chatter = [{"role": "user", "content": "and now?"}]
    text = "the quick brown fox jumps over the lazy dog and runs away"
    assert not switch.should_guess("a", chatter)
    switch.learn("a", [{"role": "assistant", "content": text}, *chatter], text)
    assert switch.should_guess("a", chatter)  # this chat repeats itself
    assert not switch.should_guess("b", chatter)
    for _ in range(3):
        switch.learn("a", chatter, "something entirely new every single time it answers")
    assert not switch.should_guess("a", chatter)


# ---------------------------------------------------------------- running the engine


async def _ask(adapter: LlamaCppAdapter, model_id: str, **extra: Any) -> list[ProviderStreamChunk]:
    request = ProviderRequest(model_id=model_id, messages=[{"role": "user", "content": "hi"}], extra_body=extra)
    return [chunk async for chunk in adapter.stream_chat(request)]


async def test_a_question_loads_the_model_first(manager: EngineManager, config: HarnessConfig) -> None:
    adapter = LlamaCppAdapter(config, manager)
    listed = {m.model_id: m for m in await adapter.list_models()}
    assert len(listed) == 5 and not any(m.is_loaded for m in listed.values())
    assert listed["maker/tiny"].reasoning_levels == ["off", "on"]
    # What it would get, so the app can say from the start how long a chat may become
    tiny = listed["maker/tiny"]
    assert (tiny.context_length, tiny.planned_context_length) == (None, 16384)

    chunks = await _ask(adapter, "maker/tiny", chat_template_kwargs={"enable_thinking": False})
    assert chunks[0].load_progress is not None and chunks[0].load_progress.model == "Tiny"
    text = "".join(c.content_delta for c in chunks)
    assert text.startswith('Hello from maker/tiny {"enable_thinking": false}')
    assert any(c.prompt_progress for c in chunks)
    timing = next(c.timing for c in chunks if c.timing)
    assert (timing.read_ms, timing.written_tokens) == (100, 4)

    status = manager.status()
    assert (status.state, status.context_length, status.engine) == ("ready", 16384, "fakes")
    again = await _ask(adapter, "maker/tiny")
    assert not any(c.load_progress for c in again)  # still loaded
    [loaded] = [m for m in await adapter.list_models() if m.is_loaded]
    assert (loaded.model_id, loaded.context_length, loaded.planned_context_length) == ("maker/tiny", 16384, None)
    await adapter.close()


async def test_speculation_is_launch_time_only_and_never_sends_dead_n_max(
    manager: EngineManager, config: HarnessConfig
) -> None:
    adapter = LlamaCppAdapter(config, manager)

    async def ask(model_id: str, prompt: str) -> tuple[int, str]:
        request = ProviderRequest(model_id=model_id, messages=[{"role": "user", "content": prompt}], chat_id="c1")
        chunks = [c async for c in adapter.stream_chat(request)]
        timing = next(c.timing for c in chunks if c.timing)
        return timing.guessed_tokens, "".join(c.content_delta for c in chunks)

    # Default `auto` on non-MTP model launches without `--spec-type` (zero drafts) and never sends `speculative.n_max`
    guessed_default, text_default = await ask("maker/tiny", "Tell me a story")
    assert guessed_default == 0
    assert "speculative.n_max" not in text_default

    # Explicit opt-in to `engram` launches with `--spec-type` and still never sends dead `speculative.n_max`
    key = "maker/Tiny-GGUF/Tiny-Q4_0"
    manager.settings.save(key, ModelSettings(load=LoadSettings(speculation="engram")))
    await manager.load("maker/tiny")
    guessed_engram, text_engram = await ask("maker/tiny", "Tell me a story")
    assert guessed_engram > 0
    assert "speculative.n_max" not in text_engram
    await adapter.close()


async def test_another_model_replaces_the_loaded_one(manager: EngineManager) -> None:
    manager.settings.save("maker/Tiny-GGUF/Tiny-Q4_0", ModelSettings(load=LoadSettings(speculation="engram")))
    await manager.load("maker/tiny")
    async for _ in manager.prepare("maker/tiny"):
        pass
    first = manager.process
    assert first is not None and first.pid is not None
    pid = first.pid
    async for _ in manager.prepare("maker/other"):
        pass
    assert not _alive(pid)
    assert manager.status().model_id == "maker/other"
    # The engine saves what it learned when it stops (when engram was explicitly enabled)
    tables = list((manager.data_dir / "engram").glob("*.bin"))
    assert len(tables) == 1 and tables[0].read_bytes() == b"x"
    await manager.unload()
    assert (manager.process, manager.status().state) == (None, "empty")


async def test_reports_progress_while_loading(manager: EngineManager) -> None:
    seen = [s.progress async for s in manager.prepare("maker/slow-load")]
    known = [p for p in seen if p is not None]
    assert known == sorted(known) and len(set(known)) >= 3


async def test_two_questions_at_once_load_only_once(
    manager: EngineManager, config: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    starts: list[list[str]] = []
    start = EngineProcess.start

    async def counting(self: EngineProcess, *extra: str) -> None:
        starts.append(self.arguments)
        await start(self, *extra)

    monkeypatch.setattr(EngineProcess, "start", counting)
    adapter = LlamaCppAdapter(config, manager)
    answers = await asyncio.gather(*(_ask(adapter, "maker/slow-load") for _ in range(3)))
    assert all("Hello from" in "".join(c.content_delta for c in a) for a in answers)
    assert len(starts) == 1
    await adapter.close()


async def test_says_why_a_model_did_not_load(manager: EngineManager, config: HarnessConfig) -> None:
    adapter = LlamaCppAdapter(config, manager)
    with pytest.raises(ProviderError, match="not enough memory"):
        await _ask(adapter, "maker/crash-on-load")
    assert manager.status().state == "failed"
    with pytest.raises(ProviderError, match="not in your model folders"):
        await _ask(adapter, "maker/nothing")
    manager.settings.save("maker/Tiny-GGUF/Tiny-Q4_0", ModelSettings(load=LoadSettings(load_mode="dio")))
    with pytest.raises(ProviderError, match="does not accept the value of --load-mode: not possible"):
        await _ask(adapter, "maker/tiny")
    await adapter.close()


async def test_says_why_an_answer_broke_off(manager: EngineManager, config: HarnessConfig) -> None:
    adapter = LlamaCppAdapter(config, manager)
    with pytest.raises(ProviderError, match="graphics chip stopped answering"):
        await _ask(adapter, "maker/crash-on-ask")
    async with asyncio.timeout(5):
        while manager.status().state != "failed":
            await asyncio.sleep(0.05)
    chunks = await _ask(adapter, "maker/tiny")  # and the next question works again
    assert chunks[-1].timing or chunks[-1].prompt_tokens
    await adapter.close()


async def test_asks_the_engine_how_much_memory_a_model_needs(manager: EngineManager) -> None:
    started = time.monotonic()
    estimate = await manager.estimate("maker/tiny", LoadSettings())
    assert time.monotonic() - started < 5  # it does not wait for the model to load
    assert (estimate.gpu, estimate.computer) == (3102 * 1024**2, 181 * 1024**2)
    assert estimate.total == estimate.gpu + estimate.computer
    assert manager.status().state == "empty"


async def test_finds_the_fastest_settings_by_trying(manager: EngineManager, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("harnass.runtime.tuning.os.cpu_count", lambda: 12)
    await manager.scanned()
    key = "maker/Tiny-GGUF/Tiny-Q4_0"
    manager.settings.save(key, ModelSettings(load=LoadSettings(context_length=4096)))
    manager.registry.engines[0].gpu = True
    await manager.start_tuning("maker/tiny")
    with pytest.raises(EngineError, match="already looking"):
        await manager.start_tuning("maker/other")
    async with asyncio.timeout(10):
        while manager.tuning.running:
            await asyncio.sleep(0.02)
    result = manager.tuning
    assert [t.write_speed for t in result.trials] == [3.0, 10.0, 8.0]
    assert result.best == 1 and "6 threads" in result.trials[1].label
    found = manager.settings.get(key).load
    assert (found.gpu_layers, found.cpu_threads, found.context_length) == (0, 6, 4096)


async def test_tuning_disables_speculation_at_launch_and_preserves_saved_choice(
    manager: EngineManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harnass.runtime.tuning.os.cpu_count", lambda: 12)
    await manager.scanned()
    key = "maker/Tiny-GGUF/Tiny-Q4_0"
    manager.settings.save(key, ModelSettings(load=LoadSettings(context_length=4096, speculation="engram")))
    manager.registry.engines[0].gpu = True
    seen_plans: list[list[str]] = []
    real_init = EngineProcess.__init__

    def spy_init(self, engine, arguments, log_path):
        if Path(log_path).name == "tuning.log":
            seen_plans.append(list(arguments))
        return real_init(self, engine, arguments, log_path)

    monkeypatch.setattr(EngineProcess, "__init__", spy_init)
    await manager.start_tuning("maker/tiny")
    async with asyncio.timeout(10):
        while manager.tuning.running:
            await asyncio.sleep(0.02)
    assert len(seen_plans) == 3 and all("--spec-type" not in line for line in seen_plans)
    assert manager.settings.get(key).load.speculation == "engram"


async def test_does_not_start_what_would_fill_the_memory(
    manager: EngineManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harnass.runtime.manager.read_memory", lambda: Memory(total=8 * 10**9, available=2 * 10**9))
    with pytest.raises(EngineError, match="needs 3.4 GB, but only 2.0 GB are free"):
        await manager.start_tuning("maker/tiny")
    assert not manager.tuning.running


async def test_a_model_that_is_too_big_is_only_loaded_on_purpose(
    manager: EngineManager, config: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harnass.runtime.manager.read_memory", lambda: Memory(total=10**4, available=10**3))
    adapter = LlamaCppAdapter(config, manager)
    with pytest.raises(ProviderError, match="needs at least .* are free"):
        await _ask(adapter, "maker/tiny")
    assert manager.status().state == "empty"
    await manager.load("maker/tiny", force=True)
    assert "Hello" in "".join(c.content_delta for c in await _ask(adapter, "maker/tiny"))
    # Loading another one would give this memory back, so it counts as free
    monkeypatch.setattr("harnass.runtime.manager.read_memory", lambda: Memory(total=10**6, available=10**3))
    assert "Hello" in "".join(c.content_delta for c in await _ask(adapter, "maker/other"))
    await adapter.close()


async def test_a_big_model_loads_by_itself_when_it_is_read_from_the_disk(
    manager: EngineManager, config: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harnass.runtime.manager.read_memory", lambda: Memory(total=10**4, available=10**3))
    adapter = LlamaCppAdapter(config, manager)
    with pytest.raises(ProviderError, match=r"Memory-map \(mmap\)"):
        await _ask(adapter, "maker/tiny")
    # Somebody who chose Memory-map once wants the next message to load the model, not a refusal
    manager.settings.save("maker/Tiny-GGUF/Tiny-Q4_0", ModelSettings(load=LoadSettings(load_mode="mmap")))
    assert "Hello" in "".join(c.content_delta for c in await _ask(adapter, "maker/tiny"))
    await adapter.close()


async def test_settings_for_one_load_are_used_but_not_saved(manager: EngineManager) -> None:
    async def ready(model_id: str = "maker/tiny") -> int | None:
        async for _ in manager.prepare(model_id):
            pass
        return manager.status().context_length

    await manager.load("maker/tiny", settings=LoadSettings(context_length=4096))
    assert await ready() == 4096
    assert manager.in_use("maker/tiny") == LoadSettings(context_length=4096)
    assert manager.in_use("maker/other") is None
    assert manager.settings.get("maker/Tiny-GGUF/Tiny-Q4_0").load == LoadSettings()
    assert not manager.settings.changed_models()

    # The app starts the model again by itself after a crash: the same settings
    process = manager.process
    assert process is not None and process.pid
    os.kill(process.pid, signal.SIGKILL)
    while manager.status().state != "failed":
        await asyncio.sleep(0.05)
    assert manager.in_use("maker/tiny") is None
    assert await ready() == 4096

    # Unloading by hand or loading another model forgets them
    await manager.unload()
    assert await ready() == 16384
    await manager.load("maker/tiny", settings=LoadSettings(context_length=4096))
    assert await ready("maker/other") == 16384
    assert await ready() == 16384
    # A plain load on purpose uses the saved ones again
    await manager.load("maker/tiny", settings=LoadSettings(context_length=4096))
    await manager.load("maker/tiny")
    assert await ready() == 16384


async def test_the_context_is_known_before_the_model_is_loaded(manager: EngineManager) -> None:
    await manager.scanned()
    assert manager.context_of("maker/tiny") == 16384
    manager.settings.save("maker/Tiny-GGUF/Tiny-Q4_0", ModelSettings(load=LoadSettings(context_length=4096)))
    assert manager.context_of("maker/tiny") == 4096
    await manager.load("maker/tiny", settings=LoadSettings(context_length=8192))
    assert manager.context_of("maker/tiny") == 8192
    assert manager.context_of("maker/unknown") is None


async def test_what_was_loaded_on_purpose_into_little_memory_starts_again(
    manager: EngineManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harnass.runtime.manager.read_memory", lambda: Memory(total=10**4, available=10**3))
    await manager.load("maker/tiny", settings=LoadSettings(load_mode="mmap"), force=True)
    async for _ in manager.prepare("maker/tiny"):
        pass
    process = manager.process
    assert process is not None and process.pid
    os.kill(process.pid, signal.SIGKILL)
    while manager.status().state != "failed":
        await asyncio.sleep(0.05)
    async for _ in manager.prepare("maker/tiny"):
        pass
    assert manager.status().state == "ready"


async def test_the_search_for_speed_can_be_stopped(manager: EngineManager) -> None:
    await manager.scanned()
    await manager.start_tuning("maker/slow-load")
    await asyncio.sleep(0.3)
    await manager.stop_tuning()
    assert not manager.tuning.running and manager.tuning.best is None
    assert manager.settings.changed_models() == set()
    assert not any(_alive(p) for p in _children())


def test_tries_only_what_makes_sense(model: LibraryModel) -> None:
    with_experts = [w.settings for w in ways_to_run(model, gpu=True, processors=12)]
    assert {"gpu_layers": "all", "cpu_expert_layers": 0, "cpu_threads": 6} in with_experts
    plain = model.model_copy(update={"experts": 0})
    assert len(ways_to_run(plain, gpu=True, processors=12)) == 3
    assert [w.settings for w in ways_to_run(plain, gpu=False, processors=2)] == [
        {"cpu_threads": 1}, {"cpu_threads": 2},
    ]


def test_uses_the_last_memory_table() -> None:
    table = [
        "| memory breakdown [MiB] | total free self model context compute unaccounted |",
        "|   - Vulkan0 (Chip) | 9000 = 5000 + (4000 = 3000 +  900 +  100) + 0 |",
        "|   - Host           |               200 = 100 +    0 +  100      |",
    ]
    smaller = [table[0], table[1].replace("4000", "2500"), table[2].replace("200", "1700")]
    assert read_memory_table([*table, *smaller]) == (2500 * 1024**2, 1700 * 1024**2)
    assert read_memory_table([]) == (0, 0)


@pytest.mark.parametrize(
    ("line", "code", "expected"),
    [
        ("error loading model architecture: unknown model architecture: 'qwen9'", 1, 'model type "qwen9"'),
        ("ggml_vulkan: vk::Device::allocateMemory: ErrorOutOfDeviceMemory", 1, "not enough memory"),
        ("tensor 'blk.1.w' data is not within the file bounds, model is corrupted", 1, "incomplete"),
        ("", -9, "memory ran out"),
        ("", -11, "crashed (SIGSEGV)"),
        ("something failed in a new way", 1, "stopped: something failed in a new way"),
        ("all good", 0, "without saying why"),
    ],
)
def test_explains_failures_in_plain_words(line: str, code: int, expected: str) -> None:
    assert expected in explain_failure(["loading", line], code)


async def test_the_engine_ends_when_the_app_is_killed(tmp_path: Path) -> None:
    app = tmp_path / "app.py"
    app.write_text(
        textwrap.dedent(
            f"""
            import asyncio, sys
            from pathlib import Path
            from harnass.runtime.engines import Engine
            from harnass.runtime.process import EngineProcess
            async def main():
                engine = Engine(path={str(FAKE)!r}, name="x", source="custom")
                process = EngineProcess(engine, ["--model", __file__, "--alias", "x"], Path({str(tmp_path / "log")!r}))
                await process.start()
                print(process.pid, flush=True)
                await asyncio.sleep(60)
            asyncio.run(main())
            """
        )
    )
    path = os.pathsep.join(["backend", os.environ.get("PYTHONPATH", "")])
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(app), stdout=asyncio.subprocess.PIPE, env={**os.environ, "PYTHONPATH": path}
    )
    assert process.stdout is not None
    engine_pid = int(await asyncio.wait_for(process.stdout.readline(), 20))
    await asyncio.sleep(0.5)
    assert _alive(engine_pid)
    process.send_signal(signal.SIGKILL)
    await process.wait()
    async with asyncio.timeout(5):
        while _alive(engine_pid):
            await asyncio.sleep(0.05)


# ---------------------------------------------------------------- finding and downloading


async def test_finds_engines_and_says_what_is_wrong_with_others(tmp_path: Path) -> None:
    unsloth = tmp_path / ".unsloth" / "llama.cpp" / "build" / "bin"
    unsloth.mkdir(parents=True)
    (unsloth / "llama-server").symlink_to(FAKE)
    registry = EngineRegistry(tmp_path / "data", home=tmp_path)
    engines = await registry.scan(["/bin/true", "/does/not/exist"])
    assert [(e.name, bool(e.problem)) for e in engines] == [("bin", True), ("not", True), ("Unsloth Studio", False)]
    assert registry.choose().version == "b1"
    with pytest.raises(EngineError, match="does not work"):
        registry.choose("/bin/true")
    with pytest.raises(EngineError, match="no longer there"):
        registry.choose("/gone")
    empty = EngineRegistry(tmp_path / "data2", home=tmp_path / "nobody")
    await empty.scan([])
    with pytest.raises(EngineError, match="Download llama.cpp first"):
        empty.choose()


# ---------------------------------------------------------------- the server and other backends


async def test_the_interface_can_use_all_of_it(config: HarnessConfig, tmp_path: Path) -> None:
    app = create_app(config, auth_token=None)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        library = (await c.get("/library")).json()
        assert library["folders"] == [str(tmp_path / "models")]
        assert {m["name"] for m in library["models"]} >= {"Tiny", "Other"}
        engines = (await c.get("/engine/engines")).json()
        assert engines["active"] == str(FAKE)

        where = {"model_id": "maker/tiny"}
        settings = (await c.get("/library/settings", params=where)).json()
        assert settings["settings"] == settings["standard"]
        changed = {"load": {"context_length": 4096}, "answer": {"temperature": 0.7}}
        preview = (await c.post("/library/preview", params=where, json=changed)).json()
        assert {"flag": "--ctx-size", "value": "4096", "by_hand": False} in preview["arguments"]
        assert not any(m["changed"] for m in (await c.get("/library")).json()["models"])
        await c.put("/library/settings", params=where, json=changed)
        assert [m["id"] for m in (await c.get("/library")).json()["models"] if m["changed"]] == ["maker/tiny"]
        assert (await c.put("/library/settings", params=where, json={"load": {"parallel": 0}})).status_code == 422
        assert (await c.get("/library/settings", params={"model_id": "x"})).status_code == 404

        session = await c.post(
            "/sessions", json={"chat_only": True, "provider": "llamacpp", "active_model_id": "maker/tiny"}
        )
        answer = await c.post(f"/sessions/{session.json()['id']}/chat", json={"message": "hi"})
        assert "event: model_loading" in answer.text and "Hello from maker/tiny" in answer.text
        assert '\\"temperature\\": 0.7' in answer.text
        overview = (await c.get("/engine")).json()
        assert (overview["status"]["state"], overview["status"]["context_length"]) == ("ready", 4096)
        assert 0 < overview["system"]["engine_memory"] < overview["system"]["memory_total"]
        pid = next(p for p in _children() if _alive(p))
        assert (await c.post("/engine/unload")).json()["state"] == "empty"
        assert not _alive(pid)
        once = {"model_id": "maker/tiny", "settings": {"context_length": 8192}}
        assert (await c.post("/engine/load", json=once)).json()["context_length"] == 8192
        seen = (await c.get("/library/settings", params=where)).json()
        assert seen["in_use"]["context_length"] == 8192 and seen["settings"]["load"]["context_length"] == 4096
        assert seen["threads"] >= 1
        by_hand = {"load": {"arguments": [{"flag": "--jinja", "enabled": False}]}}
        shown = (await c.post("/library/preview", params=where, json=by_hand)).json()
        assert "--jinja" in [a["flag"] for a in shown["app_arguments"]]
        assert "--jinja" not in [a["flag"] for a in shown["arguments"]]

        await c.post("/engine/load", json={"model_id": "maker/other"})
    assert not any(_alive(p) for p in _children())  # closing the app ends the engine


def _children() -> list[int]:
    """Return the stand-in engines started by this test run."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                command = (entry / "cmdline").read_bytes()
                parent = int((entry / "stat").read_text().rpartition(")")[2].split()[1])
            except (OSError, ValueError, IndexError):
                continue
            if FAKE.name.encode() in command and parent == os.getpid():
                found.append(int(entry.name))
    return found


async def test_other_servers_get_the_levels_from_the_model_file(config: HarnessConfig) -> None:
    class Silent(LlamaCppAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return [LoadedModelInfo(model_id="maker/tiny", provider=ProviderType.UNSLOTH_STUDIO)]

    silent = Silent(config)
    app = create_app(config, adapter_overrides={ProviderType.UNSLOTH_STUDIO: silent})
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        await c.get("/library")
        [found] = (await c.get("/models", params={"provider": "unsloth"})).json()
    assert (found["reasoning_levels"], found["default_reasoning_level"]) == (["off", "on"], "off")
    assert found["supports_preserve_thinking"] is False


async def test_a_custom_server_gets_its_own_address_and_key() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/models":
            item = {"id": "my-model", "meta": {"n_ctx": 8192, "n_ctx_train": 32768}}
            return httpx.Response(200, json={"data": [item]})
        body = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    config = HarnessConfig(custom_url="http://10.0.0.5:9000/v1/", custom_api_key="secret", lmstudio_url="http://no")
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        adapter = OpenAICompatAdapter(config, client)
        [model] = await adapter.list_models()
        assert (model.model_id, model.context_length, model.max_context_length) == ("my-model", 8192, 32768)
        assert model.provider == ProviderType.OPENAI_COMPAT
        request = ProviderRequest(model_id="my-model", messages=[])
        assert "".join([c.content_delta async for c in adapter.stream_chat(request)]) == "ok"
    assert {r.url.host for r in seen} == {"10.0.0.5"}
    assert {r.headers["authorization"] for r in seen} == {"Bearer secret"}
