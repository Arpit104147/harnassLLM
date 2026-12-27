"""Find model files on disk and work out what each of them can do. Files are only read."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from harnass.in_place import put_in_place
from harnass.runtime.gguf import GgufError, GgufHeader, read_header
from harnass.runtime.thinking import ThinkingControl, read_thinking_control


PART_RE = re.compile(r"^(?P<stem>.+)-(?P<part>\d{5})-of-(?P<parts>\d{5})$")
_QUANT_RE = re.compile(
    r"[-_.](?P<quant>(?:UD-|Mixed-)?(?:I?Q\d+(?:_[A-Z0-9]+)*|P?TQ\d+(?:_\d+)?|PQ\d+(?:_\d+)?|(?:MX|NV)FP\d+(?:_MOE)?|[BF]F?16|F32))$",
    re.IGNORECASE,
)
_GGUF_SUFFIX_RE = re.compile(r"[-_.]?gguf$", re.IGNORECASE)
# Parts of a name that say how the file was made, not which model it is
_NAME_NOISE_RE = re.compile(r"^(?:a\d+(?:\.\d+)?b|it|qat|instruct|\d+bit)$", re.IGNORECASE)
_SIZE_WORD_RE = re.compile(r"^\d+(?:\.\d+)?[bm]$", re.IGNORECASE)

# Ways of guessing ahead, as they are written in names of files
_HELPER_NAMES = {"mtp": "MTP", "dflash": "DFlash", "dspark": "DSpark", "eagle": "Eagle", "draft": "Draft"}
_HELPER_RE = re.compile(r"(?:^|[-_.])(dflash|dspark|eagle(?=-?[13])|draft)(?:er)?-?\d*(?=$|[-_.])", re.IGNORECASE)
# Only at the start of a name: elsewhere it says that the model has these layers built in
_MTP_FILE_RE = re.compile(r"^mtp(?=$|[-_.])", re.IGNORECASE)

_EMBEDDING_FAMILIES = ("bert", "nomic-bert", "jina-bert", "gemma-embedding", "t5encoder")
_DRAFTER_FAMILIES = ("dflash", "dspark", "eagle", "lilicorr")
_MAX_DEPTH = 6
_CACHE_VERSION = 1


class ModelKind(StrEnum):
    """What a model is for."""

    CHAT = "chat"
    EMBEDDING = "embedding"
    DECISION = "decision"
    DRAFTER = "drafter"


class AnswerSettings(BaseModel):
    """How a model picks its words. `None` leaves it to the model."""

    temperature: float | None = Field(default=None, ge=0, le=5)
    top_p: float | None = Field(default=None, ge=0, le=1)
    top_k: int | None = Field(default=None, ge=0, le=1_000)
    min_p: float | None = Field(default=None, ge=0, le=1)
    repeat_penalty: float | None = Field(default=None, ge=0.5, le=3)

    def given(self) -> dict[str, float]:
        """Return only the values that were chosen."""
        return self.model_dump(exclude_none=True)


class ModelFacts(BaseModel):
    """What a model file says about itself."""

    kind: ModelKind = ModelKind.CHAT
    architecture: str = ""
    parameters: str = ""
    context_length: int | None = None
    layers: int = 0
    experts: int = 0
    experts_used: int = 0
    tools: bool = False
    thinking: ThinkingControl = Field(default_factory=ThinkingControl)
    # The model can guess ahead with extra layers of its own
    mtp: bool = False
    tokenizer_id: str = ""
    # What the maker of the model recommends
    suggested: AnswerSettings = Field(default_factory=AnswerSettings)
    problem: str = ""


class LibraryModel(ModelFacts):
    """One model on disk, which can consist of several files."""

    id: str
    # Place inside its folder. Load settings are saved under it
    key: str
    name: str
    publisher: str
    quantization: str
    path: str
    size_bytes: int
    modified_at: str
    vision_path: str | None = None


class _File(BaseModel):
    path: Path
    size: int
    mtime_ns: int


def read_facts(header: GgufHeader) -> ModelFacts:
    """Work out from a file's header what the model can do."""
    family = header.architecture
    template = str(header.values.get("tokenizer.chat_template") or "")

    def number(name: str) -> int:
        value = header.model_value(name)
        return value if isinstance(value, int) else 0

    if any(key.endswith(".decision.type") for key in header.values):
        kind = ModelKind.DECISION
    elif family.startswith(_DRAFTER_FAMILIES):
        kind = ModelKind.DRAFTER
    elif family.startswith(_EMBEDDING_FAMILIES) or (number("pooling_type") and not template):
        kind = ModelKind.EMBEDDING
    else:
        kind = ModelKind.CHAT
    return ModelFacts(
        kind=kind,
        architecture=family,
        parameters=str(header.values.get("general.size_label") or ""),
        context_length=number("context_length") or None,
        layers=number("block_count"),
        experts=number("expert_count"),
        experts_used=number("expert_used_count"),
        tools=bool(re.search(r"\btools\b", template)),
        thinking=read_thinking_control(template),
        mtp=number("nextn_predict_layers") > 0,
        tokenizer_id=header.tokenizer_id,
        suggested=_suggested_settings(header.values),
    )


def _suggested_settings(values: dict[str, Any]) -> AnswerSettings:
    """Read the answer settings that makers put into their files."""
    names = {"temperature": "temp", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p"}
    found: dict[str, float] = {}
    for name, key in names.items():
        value = values.get(f"general.sampling.{key}")
        if isinstance(value, (int, float)):
            found[name] = round(value, 4)
    try:
        return AnswerSettings.model_validate(found)
    except ValidationError:
        return AnswerSettings()


def friendly_name(raw: str) -> str:
    """Turn `Qwen-AgentWorld-35B-A3B` into `Qwen AgentWorld 35B`."""
    words = [w for w in re.split(r"[-_\s]+", raw) if w and not _NAME_NOISE_RE.match(w)]
    shown = [
        _HELPER_NAMES.get(w.lower())
        or (w.upper() if _SIZE_WORD_RE.match(w) else w if re.search(r"[A-Z]|^v\d", w) else w.capitalize())
        for w in words
    ]
    return " ".join(shown) or raw


def split_name(stem: str) -> tuple[str, str]:
    """Return a file's model name and how it was compressed."""
    match = _QUANT_RE.search(stem)
    return (stem[: match.start()], match["quant"]) if match else (stem, "")


def helper_kind(name: str) -> str:
    """Return which way of guessing ahead a file is for, judged by its name. Empty for a whole model."""
    if match := _HELPER_RE.search(name):
        return _HELPER_NAMES[match[1].lower()]
    return _HELPER_NAMES["mtp"] if _MTP_FILE_RE.match(name) else ""


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _origin(path: Path, root: Path) -> tuple[str, str]:
    """Return publisher and collection from the folders above a file."""
    parts = path.relative_to(root).parts[:-1]
    for part in parts:  # the Hugging Face cache writes both into one name
        if part.startswith("models--") and part.count("--") >= 2:
            _, publisher, name = part.split("--", 2)
            return publisher, name
    if not parts:
        return "", ""
    return (parts[-2] if len(parts) > 1 else ""), parts[-1]


def _walk(root: Path) -> Iterable[_File]:
    """List the model files under a folder, leaving out hidden folders inside it."""
    base_depth = len(root.parts)
    for folder, subfolders, names in os.walk(root):
        depth = len(Path(folder).parts) - base_depth
        subfolders[:] = sorted(s for s in subfolders if not s.startswith(".")) if depth < _MAX_DEPTH else []
        for name in sorted(names):
            if name.lower().endswith(".gguf"):
                path = Path(folder) / name
                try:
                    stat = path.stat()
                except OSError:
                    continue  # a link to a file that is gone
                yield _File(path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)


def _best_vision_file(files: list[_File]) -> str | None:
    """Pick the vision file for a model. Half precision is as good as full and half the size."""
    order = {"f16": 0, "bf16": 1}
    ranked = sorted(files, key=lambda f: order.get(split_name(f.path.stem)[1].lower(), 2))
    return str(ranked[0].path) if ranked else None


def default_model_folders(home: Path | None = None) -> list[Path]:
    """Folders where other apps on this computer keep their models."""
    base = (home or Path.home()) / ".lmstudio"
    folders = [base / "models"]
    try:
        chosen = json.loads((base / "settings.json").read_text(encoding="utf-8")).get("downloadsFolder")
        if isinstance(chosen, str) and chosen:
            folders.insert(0, Path(chosen))
    except (OSError, ValueError, AttributeError):
        pass  # LM Studio is not installed, or uses its usual folder
    return [f for f in dict.fromkeys(folders) if f.is_dir()]


class ModelLibrary:
    """All models in the chosen folders. What was read from a file is remembered."""

    def __init__(self, folders: Callable[[], list[Path]], cache_path: Path) -> None:
        self._folders = folders
        self._cache_path = cache_path
        self._facts: dict[str, tuple[int, int, ModelFacts]] = {}
        self._cache_loaded = False
        self.models: list[LibraryModel] = []

    def find(self, model_id: str) -> LibraryModel | None:
        """Look a model up by ID. The compression can be left out."""
        wanted = model_id.strip().lower()
        for model in self.models:
            if model.id == wanted:
                return model
        return next((m for m in self.models if m.id.partition("@")[0] == wanted), None)

    def scan(self) -> list[LibraryModel]:
        """Look through all folders again. Can take a moment, so call it in a thread."""
        self._load_cache()
        found: dict[str, LibraryModel] = {}
        used: set[str] = set()
        for root in self._folders():
            by_folder: dict[Path, list[_File]] = {}
            for file in _walk(root):
                by_folder.setdefault(file.path.parent, []).append(file)
            for files in by_folder.values():
                for model in self._read_folder(root, files, used):
                    same = found.get(model.id)
                    if same and (same.key, same.size_bytes) == (model.key, model.size_bytes):
                        continue  # the same model in two folders
                    while model.id in found:
                        model.id += "+"
                    found[model.id] = model
        self.models = sorted(found.values(), key=lambda m: (m.name.lower(), m.size_bytes))
        self._save_cache(used)
        return self.models

    def _read_folder(self, root: Path, files: list[_File], used: set[str]) -> list[LibraryModel]:
        vision: list[_File] = []
        groups: dict[str, dict[int, _File]] = {}
        expected: dict[str, int] = {}
        for file in files:
            if file.path.name.lower().startswith("mmproj"):
                vision.append(file)
                continue
            split = PART_RE.match(file.path.stem)
            stem = split["stem"] if split else file.path.stem
            groups.setdefault(stem, {})[int(split["part"]) if split else 1] = file
            expected[stem] = int(split["parts"]) if split else 1

        models: list[LibraryModel] = []
        for stem, parts in groups.items():
            first = parts[min(parts)]
            facts = self._facts_of(first)
            used.add(str(first.path))
            if facts.architecture == "clip":  # a vision file with an unusual name
                vision.append(first)
                continue
            if facts.kind is ModelKind.CHAT and helper_kind(stem) == "MTP":  # its header looks like the model's
                facts = facts.model_copy(update={"kind": ModelKind.DRAFTER})
            missing = expected[stem] - len(parts)
            if missing:
                facts = facts.model_copy(
                    update={"problem": f"{missing} of {expected[stem]} files are missing."}
                )
            publisher, collection = _origin(first.path, root)
            collection = _GGUF_SUFFIX_RE.sub("", collection)
            own_name, quant = split_name(stem)
            a, b = _plain(collection), _plain(own_name)
            # A folder is either one model in several sizes, or a mix of different models
            name = collection if a and b and (a.startswith(b) or b.startswith(a)) else own_name
            newest = max(f.mtime_ns for f in parts.values()) / 1e9
            models.append(
                LibraryModel(
                    **facts.model_dump(),
                    id=f"{publisher}/{name}".strip("/").lower(),
                    key=(first.path.parent.relative_to(root) / stem).as_posix(),
                    name=friendly_name(name),
                    publisher=publisher,
                    quantization=quant,
                    path=str(first.path),
                    size_bytes=sum(f.size for f in parts.values()),
                    modified_at=datetime.fromtimestamp(newest, UTC).isoformat(timespec="seconds"),
                )
            )
        ids = [m.id for m in models]
        for model in models:
            if ids.count(model.id) > 1 and model.quantization:
                model.id += f"@{model.quantization.lower()}"
            if model.kind is ModelKind.CHAT:
                model.vision_path = _best_vision_file(vision)
        return models

    def _facts_of(self, file: _File) -> ModelFacts:
        known = self._facts.get(str(file.path))
        if known and known[:2] == (file.size, file.mtime_ns):
            return known[2]
        try:
            facts = read_facts(read_header(file.path))
        except (GgufError, OSError) as exc:
            facts = ModelFacts(problem=str(exc))
        self._facts[str(file.path)] = (file.size, file.mtime_ns, facts)
        return facts

    def _load_cache(self) -> None:
        if self._cache_loaded:
            return
        self._cache_loaded = True
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
            if data["version"] == _CACHE_VERSION:
                self._facts = {
                    path: (size, mtime, ModelFacts.model_validate(facts))
                    for path, (size, mtime, facts) in data["files"].items()
                }
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ValidationError):
            self._facts = {}  # only a cache: everything can be read again

    def _save_cache(self, used: set[str]) -> None:
        self._facts = {path: entry for path, entry in self._facts.items() if path in used}
        data = {
            "version": _CACHE_VERSION,
            "files": {
                path: (size, mtime, facts.model_dump(mode="json"))
                for path, (size, mtime, facts) in self._facts.items()
            },
        }
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        draft = self._cache_path.with_suffix(".tmp")
        draft.write_text(json.dumps(data), encoding="utf-8")
        put_in_place(draft, self._cache_path)


def chat_template_of(model: LibraryModel) -> str:
    """Return the template a model file comes with."""
    return str(read_header(Path(model.path)).values.get("tokenizer.chat_template") or "")
