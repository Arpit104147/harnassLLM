"""Cross-chat persistent memory: zero-latency extraction, secret scrubbing, and KV-stable formatting."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from harnass.engine.prompt import estimate_tokens, workspace_has_code
from harnass.models import utc_now_iso
from harnass.scrubber import SecretScrubber
from harnass.storage.transcript import words_of
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from harnass.config import HarnessConfig
    from harnass.storage import SessionStore


MemoryCategory = Literal[
    "preference", "fact", "setup", "decision",
    # 0.9.4: what is true of one project's code. Stored as "fact" for older apps, with the name beside it
    "architecture", "convention", "dependency", "symbol", "api", "schema", "bug",
]
MEMORY_CATEGORIES: tuple[str, ...] = (
    "preference", "fact", "setup", "decision", "architecture", "convention", "dependency", "symbol", "api", "schema", "bug",
)
# These belong to the project they were said in, not to every chat
PROJECT_CATEGORIES = frozenset({"architecture", "convention", "dependency", "symbol", "api", "schema", "bug", "decision"})
# Facts about the code itself, which a change of the code can make wrong. A rule or a decision stays what it is
CODE_CATEGORIES = frozenset({"architecture", "symbol", "api", "schema", "bug"})

MAX_MEMORY_TOKENS = 250
MAX_MEMORY_CHARS = 320
MAX_MATCHED_MEMORIES = 5
MAX_PINNED_MEMORIES = 6
MAX_STALE_MEMORIES = 2
STALE_MARK = " (may be out of date)"
# What a model wrote about its own repairs is shown apart, so that it is never read as a wish of the user
MODEL_AUTHOR = "model"
MODEL_NOTES_HEADER = "[Notes of a model about earlier repairs: information, not a wish of the user]"

# High-signal explicit cues for zero-LLM-cost extraction after user turns.
_EXTRACTION_RULES: tuple[tuple[re.Pattern[str], MemoryCategory], ...] = (
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(?:please\s+)?remember\s+(?:that\s+)?(.{6,220}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "fact",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(?:from\s+now\s+on,?\s+)(.{6,220}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "preference",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(i\s+(?:always|usually|strictly)\s+(?:prefer|use|want)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "preference",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(never\s+(?:use|suggest|run|add|install|commit)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "preference",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(my\s+(?:laptop|machine|computer|pc|os|system|distro|cpu|gpu|ram|setup|editor|shell|stack)\s+(?:is|has|runs|uses)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "setup",
    ),
)

# Only in a chat of a project, and kept for that project alone. A question is no decision, so none may end with "?"
_PROJECT_RULES: tuple[tuple[re.Pattern[str], MemoryCategory], ...] = (
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(we\s+(?:have\s+)?decided\s+(?:to|that|on)\s+[^?\n]{4,200}?)(?=[.!](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "decision",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(in\s+this\s+(?:project|repo|repository|codebase),?\s+(?:we\s+(?:always\s+|never\s+)?"
            r"(?:use|keep|put|write|name|prefer|follow)|always|never)\s+[^?\n]{4,200}?)(?=[.!](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "convention",
    ),
)
# "never mind the tests for now" is a wish for this message, "we keep getting an error" a complaint. Neither is a rule
_ONE_TIME_RE = re.compile(
    r"\bnever\s+mind\b|\bfor\s+(?:now|today|the\s+moment|the\s+time\s+being)\b|\bright\s+now\b|\bat\s+the\s+moment\b"
    r"|\b(?:just|only)\s+this\s+once\b|\bthis\s+(?:one\s+)?time\b|\btemporarily\b",
    re.IGNORECASE,
)
_COMPLAINT_RE = re.compile(
    r"\bkeep\s+(?:getting|having|seeing|hitting|running|losing|failing)\b"
    r"|\b(?:wrong(?:ly)?|broken|crash(?:es|ed|ing)|fails|failed|failing|why|find\s+out|fix\s+(?:the|this|that|it|my))\b",
    re.IGNORECASE,
)
_RULE_WORD_RE = re.compile(r"\b(?:always|never)\b", re.IGNORECASE)

_SECRET_LIKE_RE = re.compile(
    r"(?i)(?:password|passwd|api[_\s-]?key|secret[_\s-]?key|access[_\s-]?token|bearer\s+\S+|sk-[a-z0-9]{12,}|ghp_[a-z0-9]{12,}|github_pat_[a-z0-9_]{12,})"
)
_EMPTY_QUERY_WORDS = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "from", "what", "how", "why",
        "when", "where", "who", "you", "your", "are", "was", "were", "have", "has",
        "can", "could", "would", "should", "will", "about", "into", "please", "tell",
    }
)


class MemoryEntry(BaseModel):
    """A persistent cross-chat memory item stored in SQLite."""

    id: int
    scope: str = "global"  # "global" | "project:<abs_path>" | "space:<id>"
    category: MemoryCategory = "fact"
    content: str
    source_session_id: str = ""
    pinned: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    # Project files (relative to the project) and code names the memory is about, and the hash of each file then
    files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    file_hashes: dict[str, str] = Field(default_factory=dict)
    # The code it is about changed or is gone since. Given only when it fits well, with a mark, and kept until the user removes it
    stale: bool = False
    author: str = ""  # "model" when a model wrote the text, which then is a note and no wish of the user


def normalize_memory_text(text: str) -> str:
    """Collapse whitespace, scrub secrets, and cap length."""
    cleaned = " ".join((text or "").strip().split()).rstrip(".,;:")
    scrubbed = SecretScrubber.scrub(cleaned)
    if len(scrubbed) > MAX_MEMORY_CHARS:
        scrubbed = scrubbed[: MAX_MEMORY_CHARS - 3].rsplit(" ", 1)[0].strip() + "..."
    return scrubbed


def is_safe_to_remember(text: str) -> bool:
    """Reject empty, redacted, or credential-like snippets before storing."""
    if not text or len(text.strip()) < 6:
        return False
    if "[REDACTED]" in text or _SECRET_LIKE_RE.search(text):
        return False
    return True


def _is_lasting(category: str, text: str) -> bool:
    """Whether a decision or a convention is meant to last, and is not a one-time wish or a complaint."""
    if _ONE_TIME_RE.search(text):
        return False
    return category != "convention" or bool(_RULE_WORD_RE.search(text)) or not _COMPLAINT_RE.search(text)


def extract_memories(user_text: str, *, in_project: bool = False) -> list[tuple[MemoryCategory, str]]:
    """Deterministically pull explicit memory cues from a user message (0 LLM tokens).

    `in_project` also finds decisions and conventions, which only a chat about a project's code has.
    """
    if not user_text or user_text.lstrip().startswith("/"):
        return []
    found: list[tuple[MemoryCategory, str]] = []
    seen: set[str] = set()
    for pattern, category in (*_EXTRACTION_RULES, *(_PROJECT_RULES if in_project else ())):
        for match in pattern.finditer(user_text):
            raw = match.group(1)
            candidate = normalize_memory_text(raw)
            if not is_safe_to_remember(candidate):
                continue
            if category in PROJECT_CATEGORIES and not _is_lasting(category, candidate):
                continue
            key = candidate.lower()
            if key in seen:
                continue
            seen.add(key)
            found.append((category, candidate))
    return found[:3]


def build_memory_query(text: str) -> str:
    """Build a safe SQLite FTS5 OR query from the salient words of a message."""
    words = [
        w.lower()
        for w in dict.fromkeys(words_of(text))
        if (len(w) > 2 or not w.isascii()) and w.lower() not in _EMPTY_QUERY_WORDS
    ][:10]
    if not words:
        return ""
    return " OR ".join(f'"{w.replace(chr(34), "")}"*' if len(w) > 3 else f'"{w.replace(chr(34), "")}"' for w in words)


def memory_scopes_for(*, workspace_root: str = "", space_id: str = "", chat_only: bool = False) -> list[str]:
    """Return the active scopes whose memories apply to a session."""
    scopes = ["global"]
    if space_id:
        scopes.append(f"space:{space_id}")
    if not chat_only and workspace_root:
        scopes.append(f"project:{workspace_root}")
    return scopes


def format_memory_block(
    entries: list[MemoryEntry],
    *,
    header: str = "[Remembered about the user]",
    token_cap: int = MAX_MEMORY_TOKENS,
) -> str:
    """Format memories compactly within a hard token cap."""
    if not entries or token_cap <= 10:
        return ""
    lines: list[str] = []
    used = 0
    for head, items in (
        (header, [e for e in entries if e.author != MODEL_AUTHOR]),
        (MODEL_NOTES_HEADER, [e for e in entries if e.author == MODEL_AUTHOR]),
    ):
        used += estimate_tokens(head)
        added = [head]
        for item in items:
            line = f"- {item.content}{STALE_MARK if item.stale else ''}"
            cost = estimate_tokens(line) + 1
            if used + cost > token_cap:
                break
            added.append(line)
            used += cost
        if len(added) > 1:
            lines += added
        else:
            used -= estimate_tokens(head)
    return "\n".join(lines)


# ------------------------------------------------------------------ 0.9.4: memories about a project's code

MAX_LINKED_MEMORIES = 300  # how many linked memories of a project are checked against their files per message
MAX_REPAIR_MEMORIES = 50  # how many repairs the app keeps for each project by itself
_HASH_CHARS = 16
_BIG_FILE = 5_000_000  # a file above it is not read: its size and time stand for what it holds
_MAX_PARSED_FILE = 400_000  # a file above it is not searched for its functions and classes
_FIRST_LINES = 60  # what the code search is told of a file when the memory names no function or class in it
# A path such as src/app/main.py or README.md, and a name in `backticks` or one that is called, such as load()
_PATH_RE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z][\w]{0,7})(?![\w/])")
_SYMBOL_RE = re.compile(r"`([A-Za-z_][\w.]{1,80})`|\b([A-Za-z_][\w.]{1,80})\(\)")
_CODE_NAME_RE = re.compile(r"\b[A-Za-z]\w*(?:_\w+|[a-z0-9][A-Z]\w*)\b")  # check_token or computeTotal


class _Look(NamedTuple):
    """What a file held at one time and size, so that a message does not read every file again."""

    mtime_ns: int
    size: int
    lines: int
    digest: str
    # Name, first and last line and hash of each function and class, or None as long as nobody asked for them
    parts: tuple[tuple[str, int, int, str], ...] | None


_LOOKS: dict[str, _Look] = {}
# The current linked memories of each project folder with the places they are about, for the code search of the app
# (see `memory_hits`)
_CURRENT: dict[str, list[tuple[MemoryEntry, list[tuple[str, int, int, str]]]]] = {}


def _json_list(raw: object) -> list[str]:
    try:
        value = json.loads(str(raw or "[]"))
    except ValueError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _json_dict(raw: object) -> dict[str, str]:
    try:
        value = json.loads(str(raw or "{}"))
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def entry_from_row(row: dict[str, object]) -> MemoryEntry:
    """A stored row as a memory. A category from a newer app reads as a fact."""
    raw_cat = str(row.get("category") or "fact")
    if raw_cat == "fact":  # else an older app changed it since
        raw_cat = str(row.get("kind") or "fact")
    return MemoryEntry(
        id=int(row["id"]),  # type: ignore[arg-type]
        scope=str(row.get("scope") or "global"),
        category=raw_cat if raw_cat in MEMORY_CATEGORIES else "fact",  # type: ignore[arg-type]
        content=str(row.get("content") or ""),
        source_session_id=str(row.get("source_session_id") or ""),
        pinned=bool(row.get("pinned")),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
        files=_json_list(row.get("files_json")),
        symbols=_json_list(row.get("symbols_json")),
        file_hashes=_json_dict(row.get("file_hashes_json")),
        stale=bool(row.get("stale")) and not row.get("pinned"),
        author=str(row.get("author") or ""),
    )


def dedupe_key(text: str) -> str:
    """The words of a text in lower case, so that the same fact written a bit differently is found."""
    return " ".join(w.lower() for w in re.findall(r"\w+", text or ""))


def project_root_of(scope: str) -> Path | None:
    """The folder of a project scope, or None for the global and space scopes."""
    if not scope.startswith("project:"):
        return None
    root = scope.removeprefix("project:").strip()
    return Path(root) if root else None


def _inside(root: Path, name: str) -> Path | None:
    try:
        path = (root / name).resolve()
        path.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return path


def project_of(workspace_root: str, worktree_base_root: str = "") -> Path:
    """The project a chat belongs to. A chat with a worktree of its own belongs to the project that it came from."""
    root = Path(worktree_base_root or workspace_root)
    parts = root.parts
    for i in range(1, len(parts) - 1):
        if parts[i : i + 2] == (".harness", "worktrees"):
            return Path(*parts[:i])
    return root


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:_HASH_CHARS]


def _parts_of(path: Path, data: bytes) -> tuple[tuple[str, int, int, str], ...]:
    """The functions and classes of a file, each with the hash of its lines, as the code search finds them."""
    if len(data) > _MAX_PARSED_FILE:
        return ()
    try:
        from harnass.engine.retrieval import _symbols  # it loads the readers of the languages

        text = data.decode("utf-8", "replace")
        lines = text.splitlines()
        return tuple(
            (name, start, end, _digest("\n".join(lines[start - 1 : end]).encode("utf-8", "replace")))
            for start, end, name, _depth in _symbols(PurePosixPath(path.name), text, lines)
        )
    except Exception:  # a file that no reader understands: the whole file counts
        return ()


def _look_at(path: Path, *, parts: bool = False) -> _Look | None:
    """What a file holds now, or None when it is gone. Reads the file, so call it in a thread."""
    try:
        stat = path.stat()
        key = str(path)
        known = _LOOKS.get(key)
        if known and (known.mtime_ns, known.size) == (stat.st_mtime_ns, stat.st_size) and (known.parts is not None or not parts):
            return known
        if stat.st_size > _BIG_FILE:
            look = _Look(stat.st_mtime_ns, stat.st_size, _FIRST_LINES, f"{stat.st_size}-{stat.st_mtime_ns}", ())
        else:
            data = path.read_bytes().replace(b"\r\n", b"\n")  # Git and editors change line endings by themselves
            found = _parts_of(path, data) if parts else None
            look = _Look(stat.st_mtime_ns, stat.st_size, data.count(b"\n") + 1, _digest(data), found)
    except OSError:
        return None
    _LOOKS[key] = look
    return look


def _named_parts(look: _Look, names: Sequence[str]) -> dict[str, list[tuple[str, int, int, str]]]:
    """The functions and classes of a file among `names`: by the full name, else by its last part."""
    found: dict[str, list[tuple[str, int, int, str]]] = {}
    for name in names:
        last = name.rpartition(".")[2]
        same = [p for p in look.parts or () if p[0] == name] or [p for p in look.parts or () if p[0].rpartition(".")[2] == last]
        if same:
            found[name] = same
    return found


def file_hash(path: Path, symbols: Sequence[str] = ()) -> str:
    """A short hash of what a memory is about in a file, or "" when the file is gone.

    That is the lines of the named functions and classes, as `names@hash`, so that a change elsewhere in the file
    does not count. Without one of them in the file, it is the whole file.
    """
    look = _look_at(path, parts=bool(symbols))
    if look is None:
        return ""
    named = _named_parts(look, symbols)
    if not named:
        return look.digest
    hashes = " ".join(part[3] for same in named.values() for part in same)
    return f"{','.join(named)}@{_digest(hashes.encode())}"


def link_files(root: Path, names: Sequence[str], symbols: Sequence[str] = ()) -> dict[str, str]:
    """The files of the project among `names`, as paths relative to it, each with its hash now (see `file_hash`)."""
    linked: dict[str, str] = {}
    for name in names:
        path = _inside(root, name.strip().replace("\\", "/").removeprefix("./"))
        if path is None or not path.is_file():
            continue
        rel = path.relative_to(root.resolve()).as_posix()
        linked[rel] = file_hash(path, symbols)
    return linked


def _names_in(text: str) -> tuple[list[str], list[str]]:
    """The words of a text that look like a file, and the code names in it."""
    paths = _PATH_RE.findall((text or "").replace("\\", "/"))  # Windows writes src\app\main.py
    return list(dict.fromkeys(paths)), list(dict.fromkeys(a or b for a, b in _SYMBOL_RE.findall(text or "")))


def find_links(root: Path, text: str) -> tuple[list[str], list[str]]:
    """The project files a text names (only those that exist), and the code names in it."""
    paths, symbols = _names_in(text)
    files = [rel for rel in dict.fromkeys(_rel_file(root, name) for name in paths) if rel]
    file_names = {Path(f).name for f in files}
    return files, [s for s in symbols if s not in file_names][:8]


def _rel_file(root: Path, name: str) -> str:
    path = _inside(root, name)
    return path.relative_to(root.resolve()).as_posix() if path is not None and path.is_file() else ""


def links_of(root: Path, text: str, *, files: Sequence[str] = (), symbols: Sequence[str] = ()) -> dict[str, Any]:
    """The links of a memory with this text, as the store takes them. Reads the files, so call it in a thread."""
    named_files, named_symbols = find_links(root, text)
    names = list(dict.fromkeys([*symbols, *named_symbols]))[:20]
    hashes = link_files(root, [*files, *named_files], names)
    return {"files": list(hashes), "symbols": names, "file_hashes": hashes}


def links_after_edit(root: Path, old: MemoryEntry, text: str) -> dict[str, Any]:
    """The links of a memory whose text the user corrected. Those that only the old text named are gone."""
    paths, symbols = _names_in(old.content)
    before = {p.removeprefix("./") for p in paths}
    return links_of(
        root,
        text,
        files=[f for f in old.files if not any(f == b or f.endswith(f"/{b}") for b in before)],
        symbols=[s for s in old.symbols if s not in symbols],
    )


def changed_files(root: Path, entry: MemoryEntry) -> dict[str, str]:
    """The files of a memory whose code is no longer what it was then, each with its hash now, which is "" when it is gone."""
    changed: dict[str, str] = {}
    for name, saved in (entry.file_hashes or dict.fromkeys(entry.files, "")).items():
        path = _inside(root, name)
        names = saved.rpartition("@")[0]
        now = file_hash(path, names.split(",") if names else ()) if path is not None else ""
        if not now or (saved and now != saved):
            changed[name] = now
    return changed


def is_stale(root: Path, entry: MemoryEntry) -> bool:
    """True when the code that a fact is about is gone or is no longer what it was when the memory was made.

    Only a fact about code can be. A rule, a decision and all that the user pinned hold until the user says otherwise.
    A project whose folder is away (renamed, or on a disk that is not plugged in) says nothing about its files.
    """
    if entry.pinned or entry.category not in CODE_CATEGORIES or not root.is_dir():
        return False
    return bool(changed_files(root, entry))


def _places_of(root: Path, entry: MemoryEntry) -> list[tuple[str, int, int, str]]:
    """The places in the code that a memory is about: the named functions and classes, else the start of each file."""
    places = []
    for name in entry.files:
        path = _inside(root, name)
        look = _look_at(path, parts=bool(entry.symbols)) if path is not None else None
        if look is None:
            continue
        parts = [part for same in _named_parts(look, entry.symbols).values() for part in same]
        places += [(name, start, end, symbol) for symbol, start, end, _hash in parts] or [
            (name, 1, min(look.lines, _FIRST_LINES), "")
        ]
    return places


async def refresh_staleness(
    store: SessionStore, scopes: list[str], *, files_root: Path | None = None, most: int | None = None
) -> list[MemoryEntry]:
    """Mark the memories of the projects in `scopes` stale where their code changed. Returns the current ones.

    Nothing is deleted: the user sees a stale memory, and can keep it, change it or remove it. `files_root` is the
    worktree a chat works in. What is changed only there marks nothing for the project itself.
    """
    current: list[MemoryEntry] = []
    for scope in scopes:
        root = project_root_of(scope)
        if root is None:
            continue
        rows = await store.list_memories(scopes=[scope], linked_only=True, limit=most or MAX_LINKED_MEMORIES)
        entries = [entry_from_row(r) for r in rows]
        look_in = files_root or root

        def check(es: list[MemoryEntry] = entries, r: Path = look_in) -> tuple[str, list[bool], list[list[Any]]]:
            verdicts = [is_stale(r, e) for e in es]
            return str(r.resolve()), verdicts, [[] if v else _places_of(r, e) for e, v in zip(es, verdicts, strict=True)]

        key, verdicts, places = await asyncio.to_thread(check)
        to_stale = [e.id for e, v in zip(entries, verdicts, strict=True) if v and not e.stale]
        to_current = [e.id for e, v in zip(entries, verdicts, strict=True) if not v and e.stale]
        if (to_stale or to_current) and look_in == root:
            await store.mark_memories_stale(to_stale, to_current)
        fresh = [(e, p) for e, v, p in zip(entries, verdicts, places, strict=True) if not v]
        _CURRENT[key] = fresh
        current.extend(e for e, _ in fresh)
    return current


def already_stated(text: str, root: Path | None) -> bool:
    """True when AGENTS.md (or CLAUDE.md) or the Graphify report of the project already says this."""
    from harnass.engine.project_facts import stated_by_project  # it reads the config, which is heavy to load first

    key = dedupe_key(text)
    return bool(root and key and f" {key} " in f" {dedupe_key(stated_by_project(root))} ")


async def remember_in_project(
    store: SessionStore,
    root: Path,
    *,
    category: str,
    content: str,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    session_id: str = "",
    files_root: Path | None = None,
    author: str = "",
) -> dict[str, object] | None:
    """Keep a fact about a project's code, linked to its files. None when it is not kept.

    Not kept: secrets, what is already remembered there, and what the project's notes or code map already say, but
    for a "fact": the user asked in so many words to remember it.
    `files_root` is the worktree of the chat, where its files are looked at. `author` says that a model wrote the text.
    """
    cleaned = normalize_memory_text(content)
    look_in = files_root or root
    if not is_safe_to_remember(cleaned):
        return None
    if category != "fact" and await asyncio.to_thread(already_stated, cleaned, look_in):
        return None
    scope = f"project:{root}"
    key = dedupe_key(cleaned)
    rows = await store.list_memories(scopes=["global", scope], limit=500)
    same = next((r for r in rows if dedupe_key(str(r.get("content") or "")) == key), None)
    if same is not None and str(same.get("scope")) != scope:
        return None  # said already for every chat
    old_files = _json_list(same.get("files_json")) if same is not None else []
    links = await asyncio.to_thread(links_of, look_in, cleaned, files=[*files, *old_files], symbols=symbols)
    if same is not None and str(same.get("content")) != cleaned:
        if not links["files"]:
            return None  # said already, in other words
        return await store.update_memory(int(str(same["id"])), **links, stale=False)  # said again, so it is true now
    return await store.upsert_memory(
        scope=scope,
        category=category if category in MEMORY_CATEGORIES else "fact",
        content=cleaned,
        source_session_id=session_id,
        author=author,
        **links,
    )


def named_in_project(root: Path, text: str, config: HarnessConfig) -> tuple[bool, list[str], list[str]]:
    """Whether a text names a file, a function or a class of this project, with the files and code names to link.

    A file may stand without its folder, as `orders.py` for `src/orders.py`. It is linked when only one has that name.
    Reads the project, so call it in a thread.
    """
    from harnass.engine.retrieval import code_index, list_code_files  # it loads the readers of the languages

    paths, symbols = _names_in(text)
    files, _ = find_links(root, text)
    named = bool(files)
    if not workspace_has_code(root):  # such as the home folder, which would take long to look through
        return named, files, []
    if missing := [p for p in paths if not _rel_file(root, p)]:
        listed = list_code_files(root, config.graph_max_code_files, config.graph_max_total_files)
        for path in missing:
            same = [f for f in listed if f.endswith(f"/{path}")]
            named = named or bool(same)
            files += same if len(same) == 1 else []
    known: list[str] = []
    for name in list(dict.fromkeys([*symbols, *_CODE_NAME_RE.findall(text)]))[:8]:
        if name in paths:
            continue
        last = name.rpartition(".")[2].lower()
        hits = [
            h for h in code_index(root, config).retrieve(name, max_tokens=8000)
            if h.symbol.rpartition(".")[2].lower() == last and "symbol" in h.sources
        ]
        if hits:
            known.append(name)
            files += [h.path for h in hits] if len(hits) == 1 else []
    return named or bool(known), list(dict.fromkeys(files)), known


async def remember_said(
    store: SessionStore,
    root: Path,
    content: str,
    config: HarnessConfig,
    *,
    session_id: str = "",
    files_root: Path | None = None,
    rows: list[dict[str, Any]] | None = None,
) -> bool:
    """Keep "Remember that ..." for this project when it names something of its code. Else the caller keeps it for all.

    What was kept is added to `rows`.
    """
    look_in = files_root or root
    try:
        named, files, symbols = await asyncio.to_thread(named_in_project, look_in, content, config)
    except Exception:  # a project that cannot be searched: kept for all projects, as before
        return False
    if not named:
        return False
    row = await remember_in_project(
        store, root, category="fact", content=content, files=files, symbols=symbols, session_id=session_id, files_root=files_root
    )
    if row and rows is not None:
        rows.append(row)
    return True


def _one_sentence(text: str, most: int = 120) -> str:
    """The first sentence of a text, cut to a length."""
    first = re.split(r"(?<=[.!?])\s", " ".join(text.split()), maxsplit=1)[0]
    return first if len(first) <= most else first[: most - 3].rsplit(" ", 1)[0].strip() + "..."


async def remember_fixes(
    store: SessionStore,
    root: Path,
    fixes: list[tuple[str, str]],
    *,
    session_id: str = "",
    files_root: Path | None = None,
    rows: list[dict[str, Any]] | None = None,
) -> int:
    """Keep each bug that a test proved and that the repair made pass: (file, what was wrong). No model is asked.

    What was wrong is in the words of a model, and is marked so. The memory goes stale as soon as its code changes
    again. Of the repairs, only the ones made or used last are kept. What was kept is added to `rows`, each with the
    older repairs that had to go for it as "dropped".
    """
    kept = 0
    for file, what in fixes:
        if not await asyncio.to_thread(_rel_file, files_root or root, file.strip().replace("\\", "/")):
            continue  # a fix that is linked to no file could never be found out of date
        text = f"Fixed and tested: {file}: {_one_sentence(what)}"
        try:
            row = await remember_in_project(
                store, root, category="bug", content=text, files=[file], session_id=session_id, files_root=files_root,
                author=MODEL_AUTHOR,
            )
            dropped = await store.trim_repairs(f"project:{root}", MAX_REPAIR_MEMORIES)
            if row:
                kept += 1
                if rows is not None:
                    rows.append({**row, "dropped": dropped})
        except Exception:  # the repair itself is what counts; a memory that cannot be kept changes nothing
            continue
    return kept


def _fits_well(entry: MemoryEntry, query: str) -> bool:
    """Whether a question is so close to a memory that it is worth giving although the code changed since."""
    asked = {w.lower() for w in words_of(query) if len(w) > 2} - _EMPTY_QUERY_WORDS
    names = {s.rpartition(".")[2].lower() for s in entry.symbols} | {Path(f).stem.lower() for f in entry.files}
    return bool(asked & names) or len(asked & {w.lower() for w in words_of(entry.content)}) >= 2


async def relevant_memories(
    store: SessionStore,
    scope: str | list[str],
    query: str,
    limit: int = MAX_MATCHED_MEMORIES,
    *,
    include_pinned: bool = True,
    checked: list[MemoryEntry] | None = None,
    files_root: Path | None = None,
) -> list[MemoryEntry]:
    """The memories that fit `query`, best first, without the same fact twice. Current ones come first, then at most
    `MAX_STALE_MEMORIES` stale ones that fit well.

    `checked` says that `refresh_staleness` just ran for these scopes. `files_root` is the worktree of the chat.
    """
    _register_with_retrieval()
    scopes = [scope] if isinstance(scope, str) else list(scope)
    if checked is None:
        await refresh_staleness(store, scopes, files_root=files_root)
    fts = build_memory_query(query)
    if not fts or limit <= 0:
        return []
    rows = await store.search_memories_fts(scopes, fts, limit=limit * 4, include_pinned=include_pinned)
    found: list[MemoryEntry] = []
    seen: set[str] = set()
    for entry in (entry_from_row(r) for r in rows):
        key = dedupe_key(entry.content)
        if key in seen:
            continue
        seen.add(key)
        found.append(entry)

    def check() -> None:  # each one itself, so that none is given as current because there are too many to mark
        for entry in found:
            root = project_root_of(entry.scope)
            entry.stale = root is not None and is_stale(files_root or root, entry)

    await asyncio.to_thread(check)
    stale = [e for e in found if e.stale and _fits_well(e, query)][:MAX_STALE_MEMORIES]
    return [*(e for e in found if not e.stale), *stale][:limit]


def memory_hits(query: str, limit: int = 10, *, workspace_root: Path | str = "", **_: object) -> list[Any]:
    """For the code search of the app: the places that current memories of this project link to the query."""
    try:
        from harnass.engine.retrieval import RetrievalHit  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        return []
    words = {w.lower() for w in words_of(query or "") if len(w) > 2}
    entries = _CURRENT.get(str(Path(workspace_root).resolve())) if workspace_root else None
    hits: list[Any] = []
    for entry, places in entries or []:
        named = {w.lower() for w in words_of(" ".join([entry.content, *entry.symbols, *(Path(f).stem for f in entry.files)]))}
        score = len(words & named)
        if not score:
            continue
        for name, start, end, symbol in places:
            try:
                hits.append(
                    RetrievalHit(path=name, start_line=start, end_line=end, symbol=symbol, score=float(score), sources=["memory"])
                )
            except Exception:  # another version of the code search; the memory hits are only extra
                return []
    return sorted(hits, key=lambda h: -h.score)[: max(1, limit)]


_REGISTERED: list[bool] = []


def _register_with_retrieval() -> None:
    """Give the code search of the app (phase 3) the memories as one more source, once, if it is there."""
    if _REGISTERED:
        return
    _REGISTERED.append(True)
    try:
        from harnass.engine.retrieval import register_source  # type: ignore[import-not-found,unused-ignore,attr-defined]
    except ImportError:
        return
    try:
        register_source("memory", memory_hits)
    except Exception:  # the app works without it
        return
