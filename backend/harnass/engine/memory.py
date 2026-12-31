"""Cross-chat persistent memory: zero-latency extraction, secret scrubbing, and KV-stable formatting."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from harnass.engine.prompt import estimate_tokens
from harnass.models import utc_now_iso
from harnass.scrubber import SecretScrubber
from harnass.storage.transcript import words_of
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from harnass.storage import SessionStore


MemoryCategory = Literal[
    "preference", "fact", "setup", "decision",
    # 0.9.4: what is true of one project's code. Older apps read these as "fact"
    "architecture", "convention", "dependency", "symbol", "api", "schema", "bug",
]
MEMORY_CATEGORIES: tuple[str, ...] = (
    "preference", "fact", "setup", "decision", "architecture", "convention", "dependency", "symbol", "api", "schema", "bug",
)
# These belong to the project they were said in, not to every chat
PROJECT_CATEGORIES = frozenset({"architecture", "convention", "dependency", "symbol", "api", "schema", "bug", "decision"})

MAX_MEMORY_TOKENS = 250
MAX_MEMORY_CHARS = 320
MAX_MATCHED_MEMORIES = 5
MAX_PINNED_MEMORIES = 6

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
            r"(?:^|[.!?\n]\s*)((?:we|i)\s+(?:have\s+)?decided\s+(?:to|that|on)\s+.{4,200}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "decision",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(in\s+this\s+(?:project|repo|repository|codebase),?\s+(?:we\s+(?:always\s+|never\s+)?"
            r"(?:use|keep|put|write|name|prefer|follow)|always|never)\s+.{4,200}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "convention",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(my\s+(?:laptop|machine|computer|pc|os|system|distro|cpu|gpu|ram|setup|editor|shell|stack)\s+(?:is|has|runs|uses)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "setup",
    ),
)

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
    # A linked file changed or is gone since. Not given to the model, and kept until the user removes it
    stale: bool = False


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


def extract_memories(user_text: str) -> list[tuple[MemoryCategory, str]]:
    """Deterministically pull explicit memory cues from a user message (0 LLM tokens)."""
    if not user_text or user_text.lstrip().startswith("/"):
        return []
    found: list[tuple[MemoryCategory, str]] = []
    seen: set[str] = set()
    for pattern, category in _EXTRACTION_RULES:
        for match in pattern.finditer(user_text):
            raw = match.group(1)
            candidate = normalize_memory_text(raw)
            if not is_safe_to_remember(candidate):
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
    lines = [header]
    used = estimate_tokens(header)
    added = 0
    for item in entries:
        line = f"- {item.content}"
        cost = estimate_tokens(line) + 1
        if used + cost > token_cap:
            break
        lines.append(line)
        used += cost
        added += 1
    return "\n".join(lines) if added else ""


# ------------------------------------------------------------------ 0.9.4: memories about a project's code

MAX_LINKED_MEMORIES = 300  # how many linked memories of a project are checked against their files per message
_HASH_CHARS = 16
# A path such as src/app/main.py or README.md, and a name in `backticks` or one that is called, such as load()
_PATH_RE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z][\w]{0,7})(?![\w/])")
_SYMBOL_RE = re.compile(r"`([A-Za-z_][\w.]{1,80})`|\b([A-Za-z_][\w.]{1,80})\(\)")
# Hash of a file, kept while its time and size stay the same, so that a message does not read every file again
_HASHES: dict[str, tuple[int, int, str]] = {}
# The current linked memories of each project, for the code search of the app (see `memory_hits`)
_CURRENT: dict[str, list[MemoryEntry]] = {}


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
        stale=bool(row.get("stale")),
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


def file_hash(path: Path) -> str:
    """A short hash of what a file holds, or "" when it is gone."""
    try:
        stat = path.stat()
    except OSError:
        return ""
    key = str(path)
    known = _HASHES.get(key)
    if known and known[0] == stat.st_mtime_ns and known[1] == stat.st_size:
        return known[2]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:_HASH_CHARS]
    except OSError:
        return ""
    _HASHES[key] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def link_files(root: Path, names: list[str]) -> dict[str, str]:
    """The files of the project among `names`, as paths relative to it, each with its hash now."""
    linked: dict[str, str] = {}
    for name in names:
        path = _inside(root, name.strip().replace("\\", "/").removeprefix("./"))
        if path is None or not path.is_file():
            continue
        rel = path.relative_to(root.resolve()).as_posix()
        linked[rel] = file_hash(path)
    return linked


def find_links(root: Path, text: str) -> tuple[list[str], list[str]]:
    """The project files a text names (only those that exist), and the code names in it."""
    files = list(link_files(root, list(dict.fromkeys(_PATH_RE.findall(text or "")))))
    symbols = [a or b for a, b in _SYMBOL_RE.findall(text or "")]
    file_names = {Path(f).name for f in files}
    return files, [s for s in dict.fromkeys(symbols) if s not in file_names][:8]


def is_stale(root: Path, entry: MemoryEntry) -> bool:
    """True when a linked file is gone or holds something else than when the memory was made."""
    hashes = entry.file_hashes or dict.fromkeys(entry.files, "")
    for name, saved in hashes.items():
        path = _inside(root, name)
        now = file_hash(path) if path is not None else ""
        if not now or (saved and now != saved):
            return True
    return False


async def refresh_staleness(store: SessionStore, scopes: list[str]) -> list[MemoryEntry]:
    """Mark the memories of the projects in `scopes` stale where their files changed. Returns the current ones.

    Nothing is deleted: the user sees a stale memory, and can keep it, change it or remove it.
    """
    current: list[MemoryEntry] = []
    for scope in scopes:
        root = project_root_of(scope)
        if root is None:
            continue
        rows = await store.list_memories(scopes=[scope], linked_only=True, limit=MAX_LINKED_MEMORIES)
        entries = [entry_from_row(r) for r in rows]
        verdicts = await asyncio.to_thread(lambda es=entries, r=root: [is_stale(r, e) for e in es])
        to_stale = [e.id for e, v in zip(entries, verdicts, strict=True) if v and not e.stale]
        to_current = [e.id for e, v in zip(entries, verdicts, strict=True) if not v and e.stale]
        if to_stale or to_current:
            await store.mark_memories_stale(to_stale, to_current)
        fresh = [e for e, v in zip(entries, verdicts, strict=True) if not v]
        _CURRENT[str(root)] = fresh
        current.extend(fresh)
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
    files: list[str] | None = None,
    symbols: list[str] | None = None,
    session_id: str = "",
) -> dict[str, object] | None:
    """Keep a fact about a project's code, linked to its files. None when it is not kept.

    Not kept: secrets, what the project's notes or code map already say, and what is already remembered there.
    """
    cleaned = normalize_memory_text(content)
    if not is_safe_to_remember(cleaned) or await asyncio.to_thread(already_stated, cleaned, root):
        return None
    scope = f"project:{root}"
    key = dedupe_key(cleaned)
    rows = await store.list_memories(scopes=["global", scope], limit=500)
    same = next((r for r in rows if dedupe_key(str(r.get("content") or "")) == key), None)
    named_files, named_symbols = find_links(root, cleaned)
    hashes = link_files(root, [*(files or []), *named_files])
    names = list(dict.fromkeys([*(symbols or []), *named_symbols]))[:8]
    if same is not None:
        if str(same.get("scope")) != scope or str(same.get("content")) != cleaned:
            return None  # said already, in other words or for every chat
    return await store.upsert_memory(
        scope=scope,
        category=category if category in MEMORY_CATEGORIES else "fact",
        content=cleaned,
        source_session_id=session_id,
        files=list(hashes),
        symbols=names,
        file_hashes=hashes,
    )


async def remember_fixes(
    store: SessionStore, root: Path, fixes: list[tuple[str, str]], *, session_id: str = ""
) -> int:
    """Keep each bug that a test proved and that the repair made pass: (file, what was wrong). No model is asked.

    The memory goes stale as soon as its file changes again, so it is never given for code that is no longer the same.
    """
    kept = 0
    for file, what in fixes:
        if not link_files(root, [file]):
            continue  # a fix that is linked to no file could never be found out of date
        text = f"Fixed and tested: {file}: {' '.join(what.split())}"
        try:
            if await remember_in_project(store, root, category="bug", content=text, files=[file], session_id=session_id):
                kept += 1
        except Exception:  # the repair itself is what counts; a memory that cannot be kept changes nothing
            continue
    return kept


async def relevant_memories(
    store: SessionStore,
    scope: str | list[str],
    query: str,
    limit: int = MAX_MATCHED_MEMORIES,
    *,
    include_pinned: bool = True,
    checked: list[MemoryEntry] | None = None,
) -> list[MemoryEntry]:
    """The memories that fit `query`, best first, without stale ones and without the same fact twice.

    `checked` says that `refresh_staleness` just ran for these scopes, so the files are not looked at again.
    """
    _register_with_retrieval()
    scopes = [scope] if isinstance(scope, str) else list(scope)
    if checked is None:
        await refresh_staleness(store, scopes)
    fts = build_memory_query(query)
    if not fts or limit <= 0:
        return []
    rows = await store.search_memories_fts(scopes, fts, limit=limit * 2, include_pinned=include_pinned)
    found: list[MemoryEntry] = []
    seen: set[str] = set()
    for entry in (entry_from_row(r) for r in rows):
        key = dedupe_key(entry.content)
        if entry.stale or key in seen:
            continue
        seen.add(key)
        found.append(entry)
    return found[:limit]


def memory_hits(query: str, limit: int = 10, *, workspace_root: Path | str = "", **_: object) -> list[Any]:
    """For the code search of the app: the files that current memories of this project link to the query."""
    try:
        from harnass.engine.retrieval import RetrievalHit  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        return []
    words = {w.lower() for w in words_of(query or "") if len(w) > 2}
    entries = _CURRENT.get(str(Path(workspace_root))) if workspace_root else None
    hits: list[Any] = []
    for entry in entries or []:
        named = {w.lower() for w in words_of(" ".join([entry.content, *entry.symbols, *(Path(f).stem for f in entry.files)]))}
        score = len(words & named)
        if not score:
            continue
        for name in entry.files:
            try:
                hits.append(
                    RetrievalHit(
                        path=name, start_line=1, end_line=1, symbol=(entry.symbols or [""])[0], score=float(score), sources=["memory"]
                    )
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
