"""How a model is loaded: the settings a user can change, and the llama.cpp flags they become."""

from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from harnass.in_place import put_in_place
from harnass.runtime import read_chats
from harnass.runtime.engines import Engine
from harnass.runtime.library import AnswerSettings, LibraryModel


OnOffAuto = Literal["auto", "on", "off"]
Speculation = Literal[
    "engram", "auto", "mtp", "dspark", "dflash", "ngram", "mtp+ngram", "draft", "off"
]
CacheType = Literal[
    "f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"
]

DEFAULT_CONTEXT = 16_384
# The app reads the engine's address and log itself, so these cannot be changed by hand
_RESERVED_FLAGS = frozenset(
    {
        "--model", "--host", "--port", "--api-key", "--api-key-file", "--log-disable",
        "--log-file", "--log-jsonl", "--verbosity", "--help", "--version", "--list-devices",
    }
)


class ArgumentOverride(BaseModel):
    """A llama.cpp argument that was added, changed or switched off by hand."""

    flag: str = Field(pattern=r"^--?[A-Za-z][A-Za-z0-9-]*$")
    value: str = Field(default="", max_length=4_000)
    enabled: bool = True


class LoadSettings(BaseModel):
    """Settings for loading one model. `None` leaves the choice to the engine."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    engine: str = ""  # empty means the engine used for all models
    api_name: str = Field(default="", max_length=200)
    unload_after_minutes: int | None = Field(default=30, ge=1, le=10_080)
    context_length: int | None = Field(default=None, ge=256, le=10_000_000)
    gpu_layers: Literal["auto", "all"] | int = "auto"
    cpu_threads: int | None = Field(default=None, ge=1, le=1_024)
    batch_size: int | None = Field(default=None, ge=1, le=65_536)
    ubatch_size: int | None = Field(default=None, ge=1, le=65_536)
    parallel: int = Field(default=1, ge=1, le=64)
    unified_cache: bool | None = None
    context_checkpoints: int | None = Field(default=None, ge=0, le=1_024)
    thinking_budget: int | None = Field(default=None, ge=0)
    thinking_budget_message: str = Field(default="", max_length=1_000)
    rope_base: float | None = Field(default=None, gt=0)
    rope_scale: float | None = Field(default=None, gt=0)
    cache_on_gpu: bool | None = None
    load_mode: Literal["auto", "none", "mmap", "mlock", "mmap+mlock", "dio"] = "auto"
    lazy_mode: OnOffAuto = "auto"
    seed: int | None = Field(default=None, ge=0)
    experts_used: int | None = Field(default=None, ge=1)
    cpu_expert_layers: int | None = Field(default=None, ge=0)
    expert_cache_mib: int | None = Field(default=None, ge=0)
    speculation: Speculation = "auto"
    draft_model: str = ""  # ID or path of the model that guesses ahead
    chat_template: str = Field(default="", max_length=400_000)
    flash_attention: OnOffAuto = "auto"
    cache_type_k: CacheType | None = None
    cache_type_v: CacheType | None = None
    use_vision: bool = True
    arguments: list[ArgumentOverride] = Field(default_factory=list, max_length=200)


# Settings that are one flag followed by their value
_VALUE_FLAGS: tuple[tuple[str, str], ...] = (
    ("context_length", "--ctx-size"),
    ("gpu_layers", "--n-gpu-layers"),
    ("cpu_threads", "--threads"),
    ("batch_size", "--batch-size"),
    ("ubatch_size", "--ubatch-size"),
    ("parallel", "--parallel"),
    ("context_checkpoints", "--ctx-checkpoints"),
    ("thinking_budget", "--reasoning-budget"),
    ("thinking_budget_message", "--reasoning-budget-message"),
    ("rope_base", "--rope-freq-base"),
    ("rope_scale", "--rope-freq-scale"),
    ("load_mode", "--load-mode"),
    ("lazy_mode", "--lazy-mode"),
    ("seed", "--seed"),
    ("cpu_expert_layers", "--n-cpu-moe"),
    ("expert_cache_mib", "--moe-cache-mib"),
    ("flash_attention", "--flash-attn"),
    ("cache_type_k", "--cache-type-k"),
    ("cache_type_v", "--cache-type-v"),
)
_SWITCH_FLAGS: tuple[tuple[str, str], ...] = (
    ("unified_cache", "--kv-unified"),
    ("cache_on_gpu", "--kv-offload"),
)
# What each choice for guessing ahead means to the engine
_SPECULATION: dict[str, tuple[str, ...]] = {
    "engram": ("ngram-mod", "ngram-cache"),
    "mtp": ("draft-mtp",),
    "dspark": ("draft-dspark",),
    "dflash": ("draft-dflash",),
    "ngram": ("ngram-mod",),
    "mtp+ngram": ("draft-mtp", "ngram-mod"),
    "draft": ("draft-simple",),
}
_NEEDS_DRAFT_MODEL = frozenset({"dspark", "dflash", "draft"})


class SettingsProblem(ValueError):
    """The settings cannot work, with a reason for the user."""


@dataclass(frozen=True)
class LaunchArgument:
    """One argument for the engine. Switches have no value."""

    flag: str
    value: str = ""
    by_hand: bool = False


@dataclass(frozen=True)
class LaunchPlan:
    """Everything needed to start the engine for a model."""

    arguments: list[LaunchArgument]
    context_length: int
    # Flags this version of the engine does not know. They are left out
    unknown: list[str] = field(default_factory=list)

    def command_line(self) -> list[str]:
        """Return the arguments the way a program receives them."""
        return [part for arg in self.arguments for part in (arg.flag, arg.value) if part]


def _subject(flag: str) -> str:
    """Return what a flag is about, so that `--no-mmap` replaces `--mmap`."""
    return "--" + flag.removeprefix("--no-") if flag.startswith("--no-") else flag


def _speculation_arguments(
    model: LibraryModel, settings: LoadSettings, engine: Engine, tables_dir: Path, draft_path: str
) -> list[LaunchArgument]:
    is_auto = settings.speculation == "auto"
    choice = ("mtp" if model.mtp else "off") if is_auto else settings.speculation
    if choice == "off":
        return []
    if choice.startswith("mtp") and not model.mtp:
        raise SettingsProblem("This model has no MTP layers. Choose App Engram or Auto instead.")
    if choice in _NEEDS_DRAFT_MODEL and not draft_path:
        raise SettingsProblem("Choose the model that should guess ahead.")
    wanted = _SPECULATION[choice]
    kinds = [kind for kind in wanted if kind in engine.speculation_kinds]
    if not kinds:
        if is_auto:
            return []  # the standard choice must never keep a model from loading on older engines
        raise SettingsProblem(f"This engine version cannot use {', '.join(wanted)}.")
    arguments = [LaunchArgument("--spec-type", ",".join(kinds))]
    if draft_path:
        arguments.append(LaunchArgument("--spec-draft-model", draft_path))
    if "ngram-cache" in kinds:
        # Tables hold token numbers, so models share one only if they number tokens alike
        tables_dir.mkdir(parents=True, exist_ok=True)
        table = tables_dir / f"{model.tokenizer_id or 'unknown'}.bin"
        arguments.append(LaunchArgument("--lookup-cache-dynamic", str(table)))
    return arguments


def plan_launch(
    model: LibraryModel,
    settings: LoadSettings,
    engine: Engine,
    *,
    data_dir: Path,
    draft_path: str = "",
    read_chats_gb: int = 0,  # 0 keeps no read chats on the disk
) -> LaunchPlan:
    """Turn a model and its settings into arguments for one version of the engine."""
    limit = model.context_length or DEFAULT_CONTEXT
    context = settings.context_length or min(DEFAULT_CONTEXT, limit)
    values = settings.model_copy(update={"context_length": context})
    arguments = [
        LaunchArgument("--model", model.path),
        LaunchArgument("--alias", settings.api_name.strip() or model.id),
    ]
    for name, flag in _VALUE_FLAGS:
        value = getattr(values, name)
        if value is not None and value != "":
            arguments.append(LaunchArgument(flag, str(value)))
    for name, flag in _SWITCH_FLAGS:
        value = getattr(values, name)
        if value is not None:
            arguments.append(LaunchArgument(flag if value else f"--no-{flag[2:]}"))
    if settings.unload_after_minutes:
        seconds = str(settings.unload_after_minutes * 60)
        arguments.append(LaunchArgument("--sleep-idle-seconds", seconds))
    if settings.experts_used and settings.experts_used != model.experts_used:
        if not model.experts:
            raise SettingsProblem("This model has no experts to choose from.")
        if settings.experts_used > model.experts:
            raise SettingsProblem(f"This model has only {model.experts} experts.")
        override = f"{model.architecture}.expert_used_count=int:{settings.experts_used}"
        arguments.append(LaunchArgument("--override-kv", override))
    if model.vision_path and settings.use_vision:
        arguments.append(LaunchArgument("--mmproj", model.vision_path))
    if settings.chat_template.strip():
        folder = data_dir / "templates"
        folder.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(settings.chat_template.encode()).hexdigest()[:16]
        path = folder / f"{name}.jinja"
        path.write_text(settings.chat_template, encoding="utf-8")
        arguments.append(LaunchArgument("--chat-template-file", str(path)))
    arguments += _speculation_arguments(model, settings, engine, data_dir / "engram", draft_path)
    # Keeps earlier chats ready in memory. The engine's standard of 8 GB is too much for a laptop
    arguments.append(LaunchArgument("--cache-ram", "auto" if engine.auto_cache_ram else "1024"))
    arguments.append(LaunchArgument("--jinja"))
    if read_chats_gb and all(engine.knows(flag) for flag in read_chats.FLAGS):
        if limit_bytes := read_chats.limit_bytes(data_dir, read_chats_gb):
            values_of_flags = (str(read_chats.make_folder(data_dir)), str(limit_bytes // 1024**2))
            arguments += [LaunchArgument(*pair) for pair in zip(read_chats.FLAGS, values_of_flags, strict=True)]

    for override in settings.arguments:
        flag = engine.long_name(override.flag)
        if _subject(flag) in _RESERVED_FLAGS:
            raise SettingsProblem(f"The app sets {override.flag} itself, so it cannot be changed.")
        arguments = [a for a in arguments if _subject(a.flag) != _subject(flag)]
        if override.enabled:
            arguments.append(LaunchArgument(flag, override.value.strip(), by_hand=True))

    # The engine refuses to keep chats on the disk without any in memory, and a size alone is no use
    set_to = {a.flag: a.value for a in arguments}
    if set_to.get("--cache-ram") == "0" or "--cache-disk" not in set_to:
        arguments = [a for a in arguments if a.by_hand or a.flag not in read_chats.FLAGS]

    known = [a for a in arguments if engine.knows(a.flag)]
    size = next((a.value for a in known if a.flag == "--ctx-size"), "")
    return LaunchPlan(
        arguments=known,
        context_length=int(size) if size.isdigit() and int(size) else limit,
        unknown=[a.flag for a in arguments if not engine.knows(a.flag)],
    )


def parse_arguments(text: str, engine: Engine) -> list[ArgumentOverride]:
    """Read arguments pasted from a command line, such as `-ngl 99 --no-mmap`."""
    try:
        words = shlex.split(text.replace("\\\n", " "))
    except ValueError as exc:
        raise SettingsProblem("The text has an open quote.") from exc
    found: list[ArgumentOverride] = []
    for word in words:
        if word.startswith("-") and not word[1:2].isdigit():
            flag, _, value = word.partition("=")
            try:
                found.append(ArgumentOverride(flag=engine.long_name(flag), value=value))
            except ValidationError as exc:
                raise SettingsProblem(f"{flag} is not an argument.") from exc
        elif found:  # words before the first flag are the program's own name
            found[-1].value = f"{found[-1].value} {word}".strip()
    return [a for a in found if _subject(a.flag) not in _RESERVED_FLAGS]


class ModelSettings(BaseModel):
    """Everything the user chose for one model."""

    load: LoadSettings = Field(default_factory=LoadSettings)
    answer: AnswerSettings = Field(default_factory=AnswerSettings)


class SettingsStore:
    """Remembers the settings of each model in one file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, key: str) -> ModelSettings:
        """Return the saved settings of a model, or the standard ones."""
        try:
            return ModelSettings.model_validate(self._read().get(key, {}))
        except ValidationError:
            return ModelSettings()  # from another version, or edited by hand

    def changed_models(self) -> set[str]:
        """Return the models that have settings of their own."""
        return {key for key, values in self._read().items() if values}

    def chosen_engines(self) -> dict[str, list[str]]:
        """Return the engines that models have for themselves, with the models that use each."""
        chosen: dict[str, list[str]] = {}
        for key in self._read():
            if path := self.get(key).load.engine:
                chosen.setdefault(path, []).append(key)
        return chosen

    def save(self, key: str, settings: ModelSettings) -> None:
        """Save the settings of a model. Standard settings remove the entry."""
        data = self._read()
        changed = settings.model_dump(mode="json", exclude_defaults=True)
        if changed:
            data[key] = changed
        else:
            data.pop(key, None)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        draft = self._path.with_suffix(".tmp")
        draft.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        put_in_place(draft, self._path)
