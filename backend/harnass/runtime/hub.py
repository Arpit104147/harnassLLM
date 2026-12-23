"""Look for GGUF models on Hugging Face. Reads what is public there, without an account."""

from __future__ import annotations

import re
import time
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from harnass.runtime.library import PART_RE, friendly_name, split_name
from harnass.runtime.model_card import ModelCard, read_card


HUB_URL = "https://huggingface.co"
_REPO_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}$")
_PAGE = 40
_REMEMBER_S = 300.0
_MAX_CARD_CHARS = 100_000

# What a language model engine can run. Models for pictures, sound and video need other programs
_TASKS = frozenset({
    "text-generation", "image-text-to-text", "any-to-any", "audio-text-to-text", "video-text-to-text",
    "visual-question-answering", "document-question-answering", "question-answering", "summarization",
    "translation", "text2text-generation", "conversational", "feature-extraction", "sentence-similarity",
    "text-ranking", "text-classification", "token-classification", "zero-shot-classification", "fill-mask",
})
_EMBEDDING_TASKS = ("feature-extraction", "sentence-similarity")
_HELPER_NAMES = {"mtp": "MTP", "dflash": "DFlash", "dspark": "DSpark", "eagle": "Eagle", "draft": "Draft"}
_HELPER_RE = re.compile(r"(?:^|[-_.])(dflash|dspark|eagle(?=-?[13])|draft)(?:er)?-?\d*(?=$|[-_.])", re.IGNORECASE)
# Only at the start of a name: elsewhere it says that the model has these layers built in
_MTP_FILE_RE = re.compile(r"^mtp(?=[-_.])", re.IGNORECASE)
# Pieces for other programs. None of them is a model on its own
_ADD_ON_RE = re.compile(
    r"(?:^|[-_./])(?:lora|imatrix|ngram|engram|ple|adapter|control-?vector|refusal-direction)(?=$|[-_./])",
    re.IGNORECASE,
)
_SIZE_RE = re.compile(
    r"(?:^|[-_])(?P<label>(?:(?P<times>\d+)x)?E?(?P<number>\d+(?:\.\d+)?)(?P<unit>[KMB])(?:-A\d+(?:\.\d+)?B)?)(?=$|[-_.])",
    re.IGNORECASE,
)
_UNITS = {"K": 1e3, "M": 1e6, "B": 1e9}
_BITS_RE = re.compile(r"(?:^|[-_.])(?:P?T?I?Q|MXFP|NVFP|INT|B?F)(1|2|3|4|5|6|8|16|32)(?=$|[-_.])", re.IGNORECASE)
# What one weight takes up in practice, as some parts are always kept more precise
_REAL_BITS = {1: 2.4, 2: 3.1, 3: 3.9, 4: 4.8, 5: 5.7, 6: 6.9, 8: 8.5, 16: 16.0, 32: 32.0}
_HELPER_FAMILIES = ("clip", "dflash", "dspark", "eagle", "imatrix", "controlvector")

# A model needs more than its file: this much of the memory is left for the conversation
_CONVERSATION_SHARE = 0.1
# What a model can get at most when other programs are closed
_SHARE_FOR_MODELS = 0.8


class HubError(RuntimeError):
    """Hugging Face could not help, with a reason for the user."""


class HubGone(HubError):
    """The model or file is not there, or not open to everyone."""


class SearchSort(StrEnum):
    """How found models are ordered."""

    BEST = "best"
    LIKES = "likes"
    DOWNLOADS = "downloads"
    UPDATED = "updated"


_SORT_FIELDS = {SearchSort.LIKES: "likes", SearchSort.DOWNLOADS: "downloads", SearchSort.UPDATED: "lastModified"}


class FoundModel(BaseModel):
    """One model on Hugging Face, as far as it is known without its files."""

    repo: str
    name: str
    publisher: str
    downloads: int = 0
    likes: int = 0
    updated_at: str = ""
    parameters: str = ""
    architecture: str = ""
    vision: bool = False
    # None: its page does not say
    tools: bool | None = None
    thinking: bool | None = None
    # Its maker only gives it to people who sign in and accept terms
    needs_account: bool = False
    # Size of the smallest version, worked out from the names of the files
    about_bytes: int | None = None


class HubFile(BaseModel):
    """A file that can be downloaded, and how to know that it arrived in one piece."""

    path: str
    size: int
    sha256: str


class DownloadOption(BaseModel):
    """Files that belong together: one version of a model, or a helper."""

    id: str
    label: str
    kind: Literal["model", "helper"] = "model"
    files: list[HubFile]
    vision: HubFile | None = None
    size_bytes: int = 0
    # Against the memory of this computer. Empty when that is not known
    fits: Literal["now", "alone", "no", ""] = ""
    on_gpu: bool = False
    recommended: bool = False
    # Already on this computer
    here: bool = False


class ModelDetails(FoundModel):
    """Everything about one model, with the files it can be downloaded as."""

    revision: str
    license: str = ""
    made_from: str = ""
    context_length: int | None = None
    page: str = ""
    options: list[DownloadOption] = Field(default_factory=list)


class Room(BaseModel):
    """The memory of this computer, in bytes. Zero means it is not known."""

    free: int = 0
    total: int = 0
    graphics: int = 0

    @property
    def now(self) -> int:
        """About how big a model can be right now."""
        return int(self.free * (1 - _CONVERSATION_SHARE))


def is_repo(name: str) -> bool:
    """Return whether this can be the name of a model on Hugging Face."""
    return bool(_REPO_RE.match(name)) and ".." not in name


def safe_file_name(path: str) -> str | None:
    """Return the name to store a file under, or `None` for one that could end up elsewhere."""
    parts = path.split("/")
    odd = any(p in ("", ".", "..") or p.startswith("~") for p in parts)
    if odd or not path.isprintable() or "\\" in path or ":" in path:
        return None
    name = parts[-1]
    good = name.lower().endswith(".gguf") and not name.startswith((".", "-")) and len(name.encode()) <= 200
    return name if good else None


# ------------------------------------------------------------ reading names


def _helper_kind(path: str) -> str:
    """Return which way of guessing ahead a file is for, or an empty string."""
    *folders, name = path.split("/")
    for text in (name, *reversed(folders)):
        if match := _HELPER_RE.search(text):
            return _HELPER_NAMES[match[1].lower()]
        if _MTP_FILE_RE.match(text) or (text != name and text.lower() == "mtp"):
            return _HELPER_NAMES["mtp"]
    return ""


def _is_vision_file(path: str) -> bool:
    return "mmproj" in path.rpartition("/")[2].lower()


def _is_model_file(path: str) -> bool:
    stem = path[: -len(".gguf")]
    return not (_is_vision_file(path) or _helper_kind(stem) or _ADD_ON_RE.search(stem))


def _bits(label: str) -> int | None:
    """Return how strongly a file is compressed: 4 for `UD-Q4_K_XL`."""
    match = _BITS_RE.search(re.sub(r"(?<=\d)_", "-", label))
    return int(match[1]) if match else None


def _labels(stems: list[str]) -> list[str]:
    """Name each version by what sets it apart from the others."""
    words = [re.split(r"(?<=[-.])", stem) for stem in stems]
    shared = 0
    while len(stems) > 1 and all(len(w) > shared + 1 for w in words):
        word = words[0][shared]
        if any(w[shared] != word for w in words) or _bits(word.strip("-.")) or word in ("UD-", "Mixed-"):
            break
        shared += 1
    if len(stems) == 1:
        return [split_name(stems[0])[1] or stems[0]]
    return ["".join(w[shared:]) or stem for w, stem in zip(words, stems, strict=True)]


def read_options(files: list[HubFile]) -> list[DownloadOption]:
    """Sort the files of a model into versions to choose from, each with everything it needs."""
    vision: list[HubFile] = []
    groups: dict[str, dict[int, HubFile]] = {}
    expected: dict[str, int] = {}
    for file in files:
        if safe_file_name(file.path) is None:
            continue
        if _is_vision_file(file.path):
            vision.append(file)
            continue
        stem = file.path[: -len(".gguf")]
        if _ADD_ON_RE.search(stem):
            continue
        split = PART_RE.match(stem)
        stem = split["stem"] if split else stem
        groups.setdefault(stem, {})[int(split["part"]) if split else 1] = file
        expected[stem] = int(split["parts"]) if split else 1

    whole = {stem: parts for stem, parts in groups.items() if sorted(parts) == list(range(1, expected[stem] + 1))}
    models = [stem for stem in whole if not _helper_kind(stem)]
    names = [PurePosixPath(stem).name for stem in models]
    labels = dict(zip(models, _labels(names), strict=True)) if models else {}
    options = []
    for stem, parts in whole.items():
        needed = [parts[n] for n in sorted(parts)]
        option = DownloadOption(id=needed[0].path, label=labels.get(stem, ""), files=needed)
        if stem not in labels:
            option.kind = "helper"
            option.label = f"{_helper_kind(stem)} {split_name(stem)[1]}".strip()
        elif list(labels.values()).count(option.label) > 1 and "/" in stem:
            option.label += f" ({stem.rpartition('/')[0]})"
        if option.kind == "model":
            option.vision = _matching_vision(stem, vision)
        option.size_bytes = sum(f.size for f in needed) + (option.vision.size if option.vision else 0)
        options.append(option)
    return sorted(options, key=lambda o: (o.kind == "helper", o.size_bytes))


def _matching_vision(stem: str, files: list[HubFile]) -> HubFile | None:
    """Pick the vision file that lies closest to a model. Eight bits lose nothing you can see."""
    folder = PurePosixPath(stem).parent
    order = {"q8_0": 0, "f16": 1, "bf16": 2, "f32": 4}

    def rank(file: HubFile) -> tuple[bool, bool, int]:
        beside = PurePosixPath(file.path).parent
        compression = split_name(file.path[: -len(".gguf")])[1].lower()
        return beside != folder, beside not in folder.parents, order.get(compression, 3)

    return min(files, key=rank, default=None)


def judge(options: list[DownloadOption], room: Room) -> None:
    """Compare every version with the memory of this computer and recommend one."""
    for option in options:
        if room.total and option.kind == "model":
            size = option.size_bytes
            option.fits = "now" if size <= room.now else "alone" if size <= room.total * _SHARE_FOR_MODELS else "no"
            on_chip = size <= room.graphics * (1 - _CONVERSATION_SHARE)
            option.on_gpu = on_chip and option.fits != "no"

    models = [o for o in options if o.kind == "model"]
    for state in ("now", "alone"):
        fitting = [o for o in models if o.fits == state]
        strong = [o for o in fitting if (_bits(o.label) or 4) >= 3]
        # Four bits are the usual balance. More is slower, less makes mistakes
        preference = {4: 0, 5: 1, 3: 2, 6: 3, 8: 4}
        if best := strong or (fitting if len(models) == len(fitting) else []):
            chosen = min(
                best,
                key=lambda o: (preference.get(_bits(o.label) or 4, 5), "K_M" not in o.label, -o.size_bytes),
            )
            chosen.recommended = True
            return


# ------------------------------------------------------------ reading answers


def _read_model(raw: dict[str, Any]) -> FoundModel | None:
    """Read one entry of a search. `None` when this app could not run it."""
    repo = str(raw.get("id") or "")
    if not is_repo(repo):
        return None
    task = raw.get("pipeline_tag")
    if task and task not in _TASKS:
        return None
    facts = raw.get("gguf") if isinstance(raw.get("gguf"), dict) else {}
    family = str(facts.get("architecture") or "")
    template = facts.get("chat_template")
    if family.startswith(_HELPER_FAMILIES):  # these facts were read from a file beside the model
        family = ""
    publisher, _, name = repo.partition("/")
    name = re.sub(r"[-_.]?gguf$", "", name, flags=re.IGNORECASE) or name

    paths = [str(s.get("rfilename")) for s in raw.get("siblings") or [] if isinstance(s, dict)]
    ggufs = [p for p in paths if p.lower().endswith(".gguf")]
    models = [p for p in ggufs if _is_model_file(p)]
    # The weights are sometimes counted from an extra file. The real model has a chat template
    counted = int(facts.get("total") or 0) if family and (template or task in _EMBEDDING_TASKS) else 0
    size = _SIZE_RE.search(name)
    weights: float = counted
    if size and not counted and not any(PART_RE.match(PurePosixPath(p).stem) for p in models):
        weights = float(size["number"]) * int(size["times"] or 1) * _UNITS[size["unit"].upper()]
    strengths = [b for p in models if (b := _bits(PurePosixPath(p).stem))]
    about = int(weights * _REAL_BITS[min(strengths)] / 8) if strengths and weights else None
    if about is None and len(models) == 1 and counted:
        about = int(facts.get("totalFileSize") or 0) or None
    if size:
        parameters = size["label"].upper()
    else:
        parameters = f"{counted / 1e9:.{0 if counted >= 1e10 else 1}f}B" if counted >= 1e8 else ""
    return FoundModel(
        repo=repo,
        name=friendly_name(name),
        publisher=publisher,
        downloads=int(raw.get("downloads") or 0),
        likes=int(raw.get("likes") or 0),
        updated_at=str(raw.get("lastModified") or ""),
        parameters=parameters,
        architecture=family,
        vision=any(_is_vision_file(p) for p in ggufs),
        tools=bool(re.search(r"\btools\b", template)) if isinstance(template, str) else None,
        # Only read, never run: this text can come from anybody
        thinking=bool(re.search(r"enable_thinking|reasoning_effort", template)) if isinstance(template, str) else None,
        needs_account=bool(raw.get("gated")),
        about_bytes=about,
    )


def _tag(raw: dict[str, Any], start: str) -> str:
    """Return what follows `start` in the tags of a model."""
    tags = [t for t in raw.get("tags") or [] if isinstance(t, str) and t.startswith(start)]
    return tags[0].removeprefix(start) if tags else ""


class HubClient:
    """Asks Hugging Face, and remembers its answers for a few minutes."""

    def __init__(self, url: str = HUB_URL) -> None:
        self.url = url.rstrip("/")
        self.http = httpx.AsyncClient(
            base_url=self.url,
            headers={"User-Agent": "harnassLLM"},
            timeout=httpx.Timeout(60, connect=10),
            follow_redirects=True,
        )
        self._answers: dict[str, tuple[float, httpx.Response]] = {}

    async def close(self) -> None:
        """Close open connections."""
        await self.http.aclose()

    async def _ask(self, path: str, params: dict[str, Any] | None = None, *, fresh: bool = False) -> httpx.Response:
        key = f"{path} {params}"
        known = self._answers.get(key)
        if known and not fresh and time.monotonic() - known[0] < _REMEMBER_S:
            return known[1]
        try:
            response = await self.http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise HubError("Hugging Face cannot be reached. Check the internet connection.") from exc
        explain_refusal(response)
        self._answers = {k: v for k, v in list(self._answers.items())[-60:] if k != key}
        self._answers[key] = (time.monotonic(), response)
        return response

    async def search(self, words: str, sort: SearchSort, cursor: str = "") -> tuple[list[FoundModel], int, str]:
        """Return models, how many were left out because they are for other programs, and the next page."""
        params: dict[str, Any] = {
            "filter": "gguf",
            "limit": _PAGE,
            "expand[]": [
                "gguf", "downloads", "likes", "lastModified", "tags", "gated", "pipeline_tag", "siblings",
            ],
        }
        if words:
            params["search"] = words
        if field := _SORT_FIELDS.get(sort):
            params |= {"sort": field, "direction": -1}
        if cursor:
            params["cursor"] = cursor
        response = await self._ask("/api/models", params)
        try:
            entries = response.json()
            following = response.links.get("next", {}).get("url", "")
            after = httpx.URL(following).params.get("cursor", "") if following else ""
        except (ValueError, httpx.InvalidURL) as exc:
            raise HubError("Hugging Face sent an unexpected answer.") from exc
        if not isinstance(entries, list):
            raise HubError("Hugging Face sent an unexpected answer.")
        read = [_read_model(e) for e in entries if isinstance(e, dict)]
        found = [m for m in read if m]
        return found, len(read) - len(found), after

    async def details(self, repo: str, *, fresh: bool = False) -> ModelDetails:
        """Return everything about one model, with exact sizes."""
        if not is_repo(repo):
            raise HubGone("This is not the name of a model on Hugging Face.")
        response = await self._ask(f"/api/models/{repo}", {"blobs": "true"}, fresh=fresh)
        try:
            raw = response.json()
            raw = {**raw, "pipeline_tag": None}  # somebody chose it, so show it whatever it is for
            model, revision = _read_model(raw), str(raw["sha"])
        except (ValueError, KeyError, TypeError) as exc:
            raise HubError("Hugging Face sent an unexpected answer.") from exc
        if model is None or not re.fullmatch(r"[0-9a-f]{7,64}", revision):
            raise HubError("Hugging Face sent an unexpected answer.")
        files = [
            HubFile(path=s["rfilename"], size=s["size"], sha256=s["lfs"]["sha256"])
            for s in raw.get("siblings") or []
            if isinstance(s.get("lfs"), dict) and isinstance(s.get("size"), int) and s["size"] > 0
            and re.fullmatch(r"[0-9a-f]{64}", str(s["lfs"].get("sha256")))
        ]
        facts = raw.get("gguf") if isinstance(raw.get("gguf"), dict) else {}
        length = facts.get("context_length")
        return ModelDetails(
            **model.model_dump(),
            revision=revision,
            license=_tag(raw, "license:"),
            made_from=_tag(raw, "base_model:quantized:") or _tag(raw, "base_model:finetune:"),
            context_length=length if isinstance(length, int) and model.architecture else None,
            page=f"{self.url}/{model.repo}",
            options=read_options(files),
        )

    async def card(self, repo: str) -> ModelCard:
        """Return the page a model's maker wrote about it."""
        if not is_repo(repo):
            raise HubGone("This is not the name of a model on Hugging Face.")
        response = await self._ask(f"/{repo}/raw/main/README.md")
        return read_card(response.text[:_MAX_CARD_CHARS], f"{self.url}/{repo}")


def explain_refusal(response: httpx.Response) -> None:
    """Turn an error from Hugging Face into a sentence for the user."""
    code = response.status_code
    if code < 400:
        return
    if response.headers.get("x-error-code") == "GatedRepo":
        raise HubGone("The maker of this model only gives it to people who sign in on Hugging Face.")
    if code in (401, 403, 404, 410):
        raise HubGone("This is no longer on Hugging Face, or it is private.")
    if code == 429:
        raise HubError("Hugging Face asks for a short break after many requests. Try again in a few minutes.")
    raise HubError(f"Hugging Face has a problem right now (error {code}). Try again later.")
