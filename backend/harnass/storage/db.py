"""Async SQLite persistence for sessions, messages, and step logs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from enum import StrEnum
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

import aiosqlite

from harnass.config import HarnessConfig, ProviderType, ReasoningMode, RolloverMode, TerminalMode
from harnass.models import (
    AnswerTiming,
    ArchiveChunkRecord,
    Attachment,
    DocumentSource,
    ChatMessage,
    CloudSpending,
    CloudUse,
    FtsHit,
    MemoryNote,
    SessionInfo,
    StepRecord,
    StoredMessage,
    SummaryUse,
    ToolCall,
    utc_now_iso,
)
from harnass.storage.transcript import build_fts_queries


_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    workspace_root TEXT NOT NULL,
    title TEXT NOT NULL,
    provider TEXT NOT NULL,
    active_model_id TEXT NOT NULL,
    web_enabled INTEGER NOT NULL DEFAULT 0,
    shell_enabled INTEGER NOT NULL DEFAULT 0,
    chat_only INTEGER NOT NULL DEFAULT 0,
    research INTEGER NOT NULL DEFAULT 0,
    space_id TEXT NOT NULL DEFAULT '',
    worktree_branch TEXT NOT NULL DEFAULT '',
    worktree_base_root TEXT NOT NULL DEFAULT '',
    data_analysis_enabled INTEGER NOT NULL DEFAULT 0,
    terminal_mode TEXT NOT NULL DEFAULT 'advanced',
    reasoning_mode TEXT NOT NULL DEFAULT 'fast',
    reasoning_level TEXT NOT NULL DEFAULT '',
    preserve_thinking INTEGER NOT NULL DEFAULT 0,
    rollover_mode TEXT NOT NULL DEFAULT 'auto',
    auto_rollover_strategy TEXT NOT NULL DEFAULT '',
    active_handoff_note TEXT NOT NULL DEFAULT '',
    compressed_summary TEXT NOT NULL DEFAULT '',
    compressed_summary_mode TEXT NOT NULL DEFAULT '',
    compressed_summary_updated_at TEXT NOT NULL DEFAULT '',
    last_prompt_tokens INTEGER NOT NULL DEFAULT 0,
    last_prefix_hash TEXT NOT NULL DEFAULT '',
    last_prefix_len INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    parent_session_id TEXT NOT NULL DEFAULT '',
    forked_from_message_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    thinking TEXT NOT NULL DEFAULT '',
    thinking_tokens INTEGER,
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    tool_call_id TEXT,
    tool_name TEXT,
    model_id TEXT,
    skill_note TEXT NOT NULL DEFAULT '',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    timing_json TEXT,
    diff TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    routed_skill TEXT NOT NULL DEFAULT '',
    compact_content TEXT NOT NULL DEFAULT '',
    -- What the app kept in its memory from this message, for the line below it and its Undo (`MemoryNote`)
    memory_notes_json TEXT NOT NULL DEFAULT '[]',
    is_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    step_number INTEGER NOT NULL,
    model_id TEXT NOT NULL,
    intent TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    status TEXT NOT NULL,
    mistake_diagnosis TEXT,
    error_snippet TEXT,
    scratch_log_path TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS archive_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    chunk_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'rollover',
    turn_start INTEGER NOT NULL,
    turn_end INTEGER NOT NULL,
    file_path TEXT NOT NULL,
    line_count INTEGER NOT NULL,
    summary TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE,
    UNIQUE(session_id, chunk_name)
);

CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
    session_id UNINDEXED,
    chunk_name UNINDEXED,
    file_path UNINDEXED,
    line_no UNINDEXED,
    turn_index UNINDEXED,
    role UNINDEXED,
    content,
    tokenize = "porter unicode61 remove_diacritics 2 categories 'L* M* N* Co'"
);

-- The passages of attached files. Marks such as Hindi vowel signs belong to their word
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(
    session_id UNINDEXED,
    doc_id UNINDEXED,
    turn_index UNINDEXED,
    passage UNINDEXED,
    place UNINDEXED,
    content,
    tokenize = "porter unicode61 remove_diacritics 2 categories 'L* M* N* Co'"
);

CREATE INDEX IF NOT EXISTS idx_messages_session_active
    ON messages(session_id, is_archived, id);
CREATE INDEX IF NOT EXISTS idx_steps_session
    ON steps(session_id, step_number);
CREATE INDEX IF NOT EXISTS idx_archives_session
    ON archive_chunks(session_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'global',
    category TEXT NOT NULL DEFAULT 'fact',
    content TEXT NOT NULL,
    content_key TEXT NOT NULL,
    source_session_id TEXT NOT NULL DEFAULT '',
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    -- 0.9.4: the project files and names a memory is about, and the hash of each file when it was true
    files_json TEXT NOT NULL DEFAULT '[]',
    symbols_json TEXT NOT NULL DEFAULT '[]',
    file_hashes_json TEXT NOT NULL DEFAULT '{}',
    stale INTEGER NOT NULL DEFAULT 0,
    -- The kind of a memory about code. `category` stays one of the four that 0.9.3 knows, so that it can read the row
    kind TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '', -- 'model' when a model wrote the text, empty when the user did
    last_used TEXT NOT NULL DEFAULT '',
    -- What the files of a pinned memory were like when the user was told that they changed. Empty when they did not
    told TEXT NOT NULL DEFAULT '',
    UNIQUE(scope, content_key)
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    memory_id UNINDEXED,
    scope UNINDEXED,
    content,
    tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS chat_spaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS space_documents (
    id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    kind TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    path TEXT NOT NULL,
    pages INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    ocr TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (space_id) REFERENCES chat_spaces(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_space_docs_space
    ON space_documents(space_id, id);

CREATE TABLE IF NOT EXISTS online_contexts (
    model_id TEXT PRIMARY KEY,
    context_length INTEGER NOT NULL
);

-- What services on the internet took, only as numbers. The sums stay when a chat is deleted
CREATE TABLE IF NOT EXISTS cloud_use (
    day TEXT NOT NULL,
    session_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    read_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    written_tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    -- How many of the requests had no token counts from the service, so that the app guessed them
    estimated_requests INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, session_id, model_id, currency)
);

-- Every time a chat was shortened, with its size before and after. Chats from before it have no rows
CREATE TABLE IF NOT EXISTS shortenings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    tokens_before INTEGER NOT NULL,
    tokens_after INTEGER NOT NULL,
    automatic INTEGER NOT NULL,
    -- The archive record that belongs to it. Empty when only results of tools were shortened
    chunk_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    -- What the model took to write the summary, as JSON (`SummaryUse`). Empty when no model was asked
    summary_use TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

-- What the project's tests said after the work of a message. Chats from before it have no rows
CREATE TABLE IF NOT EXISTS check_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    good INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    -- How the run of the tests ended, such as skipped or could_not_start. Empty where it was not kept
    status TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);
"""


_SESSIONS = """
    SELECT sessions.*, online_contexts.context_length AS online_context_length
    FROM sessions LEFT JOIN online_contexts
    ON sessions.provider = 'openai_compat' AND context_key(sessions.active_model_id) = online_contexts.model_id
"""


# The use of a chat with that of its agents, each once. A branch has a parent too, but no role, and stays out
_OF_CHAT = "(session_id = ? OR session_id IN (SELECT id FROM sessions WHERE parent_session_id = ? AND agent_role != ''))"


class SameMemory(Exception):
    """A memory would get the text of another one."""


def _known[Member: StrEnum](kind: type[Member], value: str, otherwise: Member) -> Member:
    """A value from a newer version of the app is not known here. One such chat must not hide all the others."""
    return kind(value) if value in kind else otherwise


_STRATEGIES = ("archive", "fast_compress", "smart_compress")


def _strategy(value: Any) -> Any:
    """How a chat shortens itself. An unknown or empty value means: as in the settings."""
    return value if value in _STRATEGIES else ""


class SessionStore:
    """Manages async SQLite storage for sessions, active turns, and step history."""

    def __init__(self, db_path: Path, *, config: HarnessConfig | None = None) -> None:
        self.db_path = db_path
        self._config = config
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialize multi-statement SQLite writes and roll back cleanly on failure."""
        conn = self._require_conn()
        async with self._lock:
            try:
                yield conn
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def initialize(self) -> None:
        """Open SQLite connection and initialize schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.create_function("context_key", 1, self._context_key)
        await self._conn.executescript(_SCHEMA_SQL)
        # Migrate pre-Phase-4 sessions DBs cleanly if column missing
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            cols = {r["name"] for r in await cur.fetchall()}
        if "rollover_mode" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN rollover_mode TEXT NOT NULL DEFAULT 'auto'"
            )
        if "auto_rollover_strategy" not in cols:  # 0.9.4: empty means as in the settings, so old chats stay as they were
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN auto_rollover_strategy TEXT NOT NULL DEFAULT ''")
        if "active_handoff_note" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN active_handoff_note TEXT NOT NULL DEFAULT ''"
            )
        if "reasoning_level" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN reasoning_level TEXT NOT NULL DEFAULT ''"
            )
        if "preserve_thinking" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN preserve_thinking INTEGER NOT NULL DEFAULT 0"
            )
        if "research" not in cols:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN research INTEGER NOT NULL DEFAULT 0")
        if "chat_only" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN chat_only INTEGER NOT NULL DEFAULT 0"
            )
        if "pinned" not in cols:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        if "shell_enabled" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN shell_enabled INTEGER NOT NULL DEFAULT 0"
            )
        if "parent_session_id" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN parent_session_id TEXT NOT NULL DEFAULT ''"
            )
        if "agent_role" not in cols:  # 0.9.4: the role of an agent of Multi-Agent Mode, empty for every other chat
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN agent_role TEXT NOT NULL DEFAULT ''")
        if "forked_from_message_id" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN forked_from_message_id INTEGER"
            )
        if "space_id" not in cols:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN space_id TEXT NOT NULL DEFAULT ''")
        if "worktree_branch" not in cols:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN worktree_branch TEXT NOT NULL DEFAULT ''")
        if "worktree_base_root" not in cols:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN worktree_base_root TEXT NOT NULL DEFAULT ''")
        if "data_analysis_enabled" not in cols:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN data_analysis_enabled INTEGER NOT NULL DEFAULT 0")
        if "compressed_summary" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN compressed_summary TEXT NOT NULL DEFAULT ''"
            )
        if "compressed_summary_mode" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN compressed_summary_mode TEXT NOT NULL DEFAULT ''"
            )
        if "compressed_summary_updated_at" not in cols:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN compressed_summary_updated_at TEXT NOT NULL DEFAULT ''"
            )
        async with self._conn.execute("PRAGMA table_info(messages)") as cur:
            msg_cols = {r["name"] for r in await cur.fetchall()}
        if "skill_note" not in msg_cols:
            await self._conn.execute(
                "ALTER TABLE messages ADD COLUMN skill_note TEXT NOT NULL DEFAULT ''"
            )
        if "thinking_tokens" not in msg_cols:
            await self._conn.execute(
                "ALTER TABLE messages ADD COLUMN thinking_tokens INTEGER"
            )
        if "attachments_json" not in msg_cols:
            await self._conn.execute(
                "ALTER TABLE messages ADD COLUMN attachments_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "timing_json" not in msg_cols:
            await self._conn.execute("ALTER TABLE messages ADD COLUMN timing_json TEXT")
        if "diff" not in msg_cols:
            await self._conn.execute("ALTER TABLE messages ADD COLUMN diff TEXT NOT NULL DEFAULT ''")
        if "sources_json" not in msg_cols:
            await self._conn.execute("ALTER TABLE messages ADD COLUMN sources_json TEXT NOT NULL DEFAULT '[]'")
        if "routed_skill" not in msg_cols:
            await self._conn.execute("ALTER TABLE messages ADD COLUMN routed_skill TEXT NOT NULL DEFAULT ''")
        if "compact_content" not in msg_cols:
            await self._conn.execute("ALTER TABLE messages ADD COLUMN compact_content TEXT NOT NULL DEFAULT ''")
        if "memory_notes_json" not in msg_cols:
            await self._conn.execute("ALTER TABLE messages ADD COLUMN memory_notes_json TEXT NOT NULL DEFAULT '[]'")
        await self._migrate_memories()
        async with self._conn.execute("PRAGMA table_info(cloud_use)") as cur:
            if "estimated_requests" not in {r["name"] for r in await cur.fetchall()}:
                await self._conn.execute(
                    "ALTER TABLE cloud_use ADD COLUMN estimated_requests INTEGER NOT NULL DEFAULT 0"
                )
        async with self._conn.execute("PRAGMA table_info(check_results)") as cur:
            if "status" not in {r["name"] for r in await cur.fetchall()}:
                await self._conn.execute("ALTER TABLE check_results ADD COLUMN status TEXT NOT NULL DEFAULT ''")
        async with self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'turns_fts'"
        ) as cur:
            fts_row = await cur.fetchone()
        if fts_row is not None and "remove_diacritics 2" not in str(fts_row["sql"] or ""):
            await self._conn.executescript(
                """
                CREATE TEMP TABLE _turns_fts_migrate AS
                    SELECT session_id, chunk_name, file_path, line_no, turn_index, role, content
                    FROM turns_fts;
                DROP TABLE turns_fts;
                CREATE VIRTUAL TABLE turns_fts USING fts5(
                    session_id UNINDEXED,
                    chunk_name UNINDEXED,
                    file_path UNINDEXED,
                    line_no UNINDEXED,
                    turn_index UNINDEXED,
                    role UNINDEXED,
                    content,
                    tokenize = "porter unicode61 remove_diacritics 2 categories 'L* M* N* Co'"
                );
                INSERT INTO turns_fts (session_id, chunk_name, file_path, line_no, turn_index, role, content)
                    SELECT session_id, chunk_name, file_path, line_no, turn_index, role, content
                    FROM _turns_fts_migrate;
                DROP TABLE _turns_fts_migrate;
                """
            )
        await self._conn.commit()

    async def _migrate_memories(self) -> None:
        """Memories from before 0.9.4 get the new columns. Their values say: no files, nothing stale."""
        conn = self._require_conn()
        async with conn.execute("PRAGMA table_info(memories)") as cur:
            mem_cols = {r["name"] for r in await cur.fetchall()}
        for name, kind in (
            ("files_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("symbols_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("file_hashes_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("stale", "INTEGER NOT NULL DEFAULT 0"),
            ("kind", "TEXT NOT NULL DEFAULT ''"),
            ("author", "TEXT NOT NULL DEFAULT ''"),
            ("last_used", "TEXT NOT NULL DEFAULT ''"),
            ("told", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in mem_cols:
                await conn.execute(f"ALTER TABLE memories ADD COLUMN {name} {kind}")

    async def close(self) -> None:
        """Close underlying SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("SessionStore not initialized. Call initialize() first.")
        return self._conn

    async def create_session(
        self,
        workspace_root: Path,
        provider: ProviderType,
        active_model_id: str,
        title: str = "New Session",
        web_enabled: bool = False,
        shell_enabled: bool = False,
        chat_only: bool = False,
        terminal_mode: TerminalMode = TerminalMode.ADVANCED,
        reasoning_mode: ReasoningMode = ReasoningMode.FAST,
        reasoning_level: str = "",
        preserve_thinking: bool = False,
        rollover_mode: RolloverMode = RolloverMode.AUTO,
        session_id: str | None = None,
        auto_rollover_strategy: str = "",
        research: bool = False,
        space_id: str = "",
        worktree_branch: str = "",
        worktree_base_root: str = "",
        data_analysis_enabled: bool = False,
    ) -> SessionInfo:
        """Create and persist a new session row."""
        now = utc_now_iso()
        sid = session_id or f"s_{uuid.uuid4().hex[:10]}"
        info = SessionInfo(
            id=sid,
            workspace_root=str(workspace_root.resolve()),
            title=title,
            provider=provider,
            active_model_id=active_model_id,
            web_enabled=web_enabled,
            shell_enabled=shell_enabled,
            chat_only=chat_only or research,
            research=research,
            space_id=space_id,
            worktree_branch=worktree_branch,
            worktree_base_root=worktree_base_root,
            data_analysis_enabled=data_analysis_enabled,
            terminal_mode=terminal_mode,
            reasoning_mode=reasoning_mode,
            reasoning_level=reasoning_level,
            preserve_thinking=preserve_thinking,
            rollover_mode=rollover_mode,
            auto_rollover_strategy=_strategy(auto_rollover_strategy),
            created_at=now,
            updated_at=now,
        )
        async with self._tx() as conn:
            await conn.execute(
                """
                INSERT INTO sessions (
                    id, workspace_root, title, provider, active_model_id,
                    web_enabled, shell_enabled, chat_only, terminal_mode, reasoning_mode, reasoning_level, preserve_thinking,
                    rollover_mode, active_handoff_note, last_prompt_tokens, last_prefix_hash, last_prefix_len,
                    created_at, updated_at, research, space_id, worktree_branch, worktree_base_root, data_analysis_enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    info.id,
                    info.workspace_root,
                    info.title,
                    info.provider.value,
                    info.active_model_id,
                    int(info.web_enabled),
                    int(info.shell_enabled),
                    int(info.chat_only),
                    info.terminal_mode.value,
                    info.reasoning_mode.value,
                    info.reasoning_level,
                    int(info.preserve_thinking),
                    info.rollover_mode.value,
                    "",
                    0,
                    "",
                    0,
                    info.created_at,
                    info.updated_at,
                    int(info.research),
                    info.space_id,
                    info.worktree_branch,
                    info.worktree_base_root,
                    int(info.data_analysis_enabled),
                ),
            )
            if info.auto_rollover_strategy:
                await conn.execute(
                    "UPDATE sessions SET auto_rollover_strategy = ? WHERE id = ?", (info.auto_rollover_strategy, info.id)
                )
        if provider == ProviderType.OPENAI_COMPAT:
            return await self.get_session(sid) or info
        return info

    def _context_key(self, model_id: str) -> str:
        # Named services include the service in their ID. Custom servers use bare IDs.
        if model_id.startswith("cloud/"):
            return model_id
        url = self._config.custom_url.strip().rstrip("/") if self._config else ""
        return f"custom/{hashlib.sha256(url.encode()).hexdigest()}/{model_id}"

    async def remember_online_contexts(self, lengths: dict[str, int]) -> None:
        """Keep the last reported capacity even if a service is unavailable at startup."""
        if lengths:
            async with self._tx() as conn:
                await conn.executemany(
                    "INSERT INTO online_contexts VALUES (?, ?) ON CONFLICT(model_id) DO UPDATE"
                    " SET context_length = excluded.context_length",
                    [(self._context_key(model_id), size) for model_id, size in lengths.items()],
                )

    async def get_session(self, session_id: str) -> SessionInfo | None:
        """Fetch a session by ID."""
        conn = self._require_conn()
        async with conn.execute(
            _SESSIONS + " WHERE id = ?", (session_id,)
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_session(row) if row is not None else None

    async def list_sessions(self, workspace_root: Path | None = None, *, agents: bool = True) -> list[SessionInfo]:
        """List sessions ordered by most recently updated. Without `agents`, those of Multi-Agent Mode are left out."""
        conn = self._require_conn()
        own = "" if agents else " AND agent_role = ''"
        if workspace_root is not None:
            query = (
                _SESSIONS + f" WHERE workspace_root = ?{own} "
                "ORDER BY updated_at DESC"
            )
            params: tuple[object, ...] = (str(workspace_root.resolve()),)
        else:
            query = _SESSIONS + f" WHERE 1{own} ORDER BY updated_at DESC"
            params = ()
        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()
        return [self._row_to_session(r) for r in rows]

    async def list_workspaces(self) -> list[str]:
        """List distinct session workspace roots ordered by most recent activity."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT workspace_root, MAX(updated_at) AS last_used "
            "FROM sessions WHERE agent_role = '' GROUP BY workspace_root ORDER BY last_used DESC"
        ) as cur:
            rows = await cur.fetchall()
        return [str(r["workspace_root"]) for r in rows if r["workspace_root"]]

    async def agent_role_of(self, session_id: str) -> str:
        """The role of a session that is an agent of Multi-Agent Mode, or "" for a chat of the user."""
        async with self._require_conn().execute("SELECT agent_role FROM sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()
        return str(row["agent_role"] or "") if row is not None else ""

    async def set_parent_session(self, session_id: str, parent_id: str, *, agent_role: str = "") -> None:
        """Tie a session to the chat it works for, such as an agent of Multi-Agent Mode (0.9.4 phase 11).

        With `agent_role`, what the session takes at services also counts for the chat, see `session_cloud_use`.
        A branch of a chat has a parent too, but no role, so its use stays its own."""
        async with self._tx() as conn:
            await conn.execute(
                "UPDATE sessions SET parent_session_id = ?, agent_role = ? WHERE id = ?", (parent_id, agent_role, session_id)
            )

    async def agent_sessions(self, parent_id: str | None = None) -> list[tuple[SessionInfo, str]]:
        """The sessions of the agents of one chat, or of all, each with its role. The oldest first."""
        where, values = ("", ()) if parent_id is None else (" AND parent_session_id = ?", (parent_id,))
        async with self._require_conn().execute(
            _SESSIONS + f" WHERE agent_role != ''{where} ORDER BY sessions.created_at, sessions.rowid", values
        ) as cur:
            return [(self._row_to_session(row), row["agent_role"]) for row in await cur.fetchall()]

    async def add_cloud_use(self, use: CloudUse) -> None:
        """Add what one question to a service on the internet took to the sums of today."""
        async with self._tx() as conn:
            await conn.execute(
                "INSERT INTO cloud_use (day, session_id, model_id, currency, requests, read_tokens, cached_tokens,"
                " written_tokens, cost, estimated_requests) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)"
                " ON CONFLICT (day, session_id, model_id, currency) DO UPDATE SET requests = requests + 1,"
                " read_tokens = read_tokens + excluded.read_tokens, cached_tokens = cached_tokens + excluded.cached_tokens,"
                " written_tokens = written_tokens + excluded.written_tokens, cost = cost + excluded.cost,"
                " estimated_requests = estimated_requests + excluded.estimated_requests",
                (
                    date.today().isoformat(), use.session_id, use.model_id, use.currency,
                    use.read_tokens, use.cached_tokens, use.written_tokens, use.cost, int(use.estimated),
                ),
            )  # fmt: skip

    async def cloud_spending(self, *, session_id: str | None = None, since: str = "") -> CloudSpending:
        """Add up what the services took, in one chat with its agents or since a day such as 2026-12-01."""
        where, values = (_OF_CHAT, (session_id, session_id)) if session_id is not None else ("day >= ?", (since,))
        total = CloudSpending()
        async with self._require_conn().execute(
            "SELECT currency, SUM(read_tokens) AS read, SUM(cached_tokens) AS cached, SUM(written_tokens) AS written,"
            f" SUM(cost) AS cost FROM cloud_use WHERE {where} GROUP BY currency ORDER BY SUM(cost) DESC",
            values,
        ) as cur:
            for row in await cur.fetchall():
                total.read_tokens += row["read"]
                total.cached_tokens += row["cached"]
                total.written_tokens += row["written"]
                if row["currency"]:
                    total.costs[row["currency"]] = round(row["cost"], 6)
                else:
                    total.unpriced = True
        return total

    async def session_cloud_use(self, session_id: str) -> list[dict[str, Any]]:
        """Return what one chat took at services on the internet, by model and currency, over all days."""
        async with self._require_conn().execute(
            "SELECT model_id, currency, SUM(requests) AS requests, SUM(estimated_requests) AS estimated_requests,"
            " SUM(read_tokens) AS read_tokens, SUM(cached_tokens) AS cached_tokens,"
            " SUM(written_tokens) AS written_tokens, SUM(cost) AS cost"
            f" FROM cloud_use WHERE {_OF_CHAT} GROUP BY model_id, currency ORDER BY model_id, currency",
            (session_id, session_id),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def session_agent_use(self, session_id: str) -> list[dict[str, Any]]:
        """Return what each role of Multi-Agent Mode took for one chat, by currency. Empty when it had no agents.

        The rows are a part of `session_cloud_use`: the use of the chat's agent sessions, split by their role.
        """
        async with self._require_conn().execute(
            "SELECT s.agent_role AS role, u.currency AS currency, SUM(u.requests) AS requests,"
            " SUM(u.estimated_requests) AS estimated_requests, SUM(u.read_tokens) AS read_tokens,"
            " SUM(u.cached_tokens) AS cached_tokens, SUM(u.written_tokens) AS written_tokens, SUM(u.cost) AS cost"
            " FROM cloud_use u JOIN sessions s ON s.id = u.session_id"
            " WHERE s.parent_session_id = ? AND s.agent_role != ''"
            " GROUP BY s.agent_role, u.currency ORDER BY s.agent_role, u.currency",
            (session_id,),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def add_check_result(self, session_id: str, turn_index: int, *, outcome: str, good: bool, status: str = "") -> None:
        """Keep what the project's tests said after the work of a message, and how their run ended."""
        async with self._tx() as conn:
            await conn.execute(
                "INSERT INTO check_results (session_id, turn_index, outcome, good, created_at, status) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, turn_index, outcome, int(good), utc_now_iso(), status),
            )

    async def check_results(self, session_id: str) -> list[dict[str, Any]]:
        """Return every test run of a chat, the oldest first."""
        async with self._require_conn().execute(
            "SELECT turn_index, outcome, good, created_at, status FROM check_results WHERE session_id = ? ORDER BY id",
            (session_id,),
        ) as cur:
            return [{**dict(row), "good": bool(row["good"])} for row in await cur.fetchall()]

    async def delete_session(self, session_id: str) -> SessionInfo | None:
        """Delete a session, cascading DB turns/steps/archives and cleaning FTS5."""
        existing = await self.get_session(session_id)
        if existing is None:
            return None
        async with self._tx() as conn:
            # Virtual FTS5 tables do not participate in ON DELETE CASCADE.
            await conn.execute(
                "DELETE FROM turns_fts WHERE session_id = ?", (session_id,)
            )
            await conn.execute("DELETE FROM doc_fts WHERE session_id = ?", (session_id,))
            await conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return existing

    async def delete_sessions_for_workspace(
        self, workspace_root: Path
    ) -> list[SessionInfo]:
        """Delete all sessions belonging to one workspace and clean their FTS5 rows."""
        sessions = await self.list_sessions(workspace_root=workspace_root)
        if not sessions:
            return []
        placeholders = ",".join("?" for _ in sessions)
        session_ids = [s.id for s in sessions]
        async with self._tx() as conn:
            await conn.execute(
                f"DELETE FROM turns_fts WHERE session_id IN ({placeholders})",
                tuple(session_ids),
            )
            await conn.execute(f"DELETE FROM doc_fts WHERE session_id IN ({placeholders})", tuple(session_ids))
            await conn.execute(
                "DELETE FROM sessions WHERE workspace_root = ?",
                (str(workspace_root.resolve()),),
            )
        return sessions

    async def update_session_settings(
        self,
        session_id: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        provider: ProviderType | None = None,
        active_model_id: str | None = None,
        web_enabled: bool | None = None,
        shell_enabled: bool | None = None,
        chat_only: bool | None = None,
        space_id: str | None = None,
        worktree_branch: str | None = None,
        worktree_base_root: str | None = None,
        data_analysis_enabled: bool | None = None,
        terminal_mode: TerminalMode | None = None,
        reasoning_mode: ReasoningMode | None = None,
        reasoning_level: str | None = None,
        preserve_thinking: bool | None = None,
        rollover_mode: RolloverMode | None = None,
        auto_rollover_strategy: str | None = None,
        active_handoff_note: str | None = None,
        compressed_summary: str | None = None,
        compressed_summary_mode: str | None = None,
        compressed_summary_updated_at: str | None = None,
        last_prompt_tokens: int | None = None,
        last_prefix_hash: str | None = None,
        last_prefix_len: int | None = None,
    ) -> SessionInfo:
        """Update mutable session settings or KV tracking state."""
        given = {
            "title": title,
            "pinned": pinned,
            "provider": provider,
            "active_model_id": active_model_id,
            "web_enabled": web_enabled,
            "shell_enabled": shell_enabled,
            "chat_only": chat_only,
            "space_id": space_id,
            "worktree_branch": worktree_branch,
            "worktree_base_root": worktree_base_root,
            "data_analysis_enabled": data_analysis_enabled,
            "terminal_mode": terminal_mode,
            "reasoning_mode": reasoning_mode,
            "reasoning_level": reasoning_level,
            "preserve_thinking": preserve_thinking,
            "rollover_mode": rollover_mode,
            "auto_rollover_strategy": None if auto_rollover_strategy is None else _strategy(auto_rollover_strategy),
            "active_handoff_note": active_handoff_note,
            "compressed_summary": compressed_summary,
            "compressed_summary_mode": compressed_summary_mode,
            "compressed_summary_updated_at": compressed_summary_updated_at,
            "last_prompt_tokens": last_prompt_tokens,
            "last_prefix_hash": last_prefix_hash,
            "last_prefix_len": last_prefix_len,
        }
        # Only what was given is written. A running answer saves its progress here, and must not
        # undo a permission that the user has just taken back
        changes = {name: value for name, value in given.items() if value is not None}
        # A new name or a pin says nothing new, so the conversation keeps its place in the list
        if not changes or changes.keys() - {"title", "pinned"}:
            changes["updated_at"] = utc_now_iso()
        async with self._tx() as conn:
            await conn.execute(
                f"UPDATE sessions SET {', '.join(f'{name} = ?' for name in changes)} WHERE id = ?",
                (*changes.values(), session_id),
            )
        updated = await self.get_session(session_id)
        if updated is None:
            raise KeyError(f"Unknown session: {session_id}")
        return updated

    async def append_message(
        self, session_id: str, message: ChatMessage, turn_index: int
    ) -> int:
        """Persist a chat message inside the active session window and return its ID."""
        tool_calls_json = json.dumps(
            [tc.model_dump() for tc in message.tool_calls], ensure_ascii=False
        )
        async with self._tx() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO messages (
                    session_id, turn_index, role, content, thinking, thinking_tokens,
                    tool_calls_json, tool_call_id, tool_name, model_id,
                    skill_note, attachments_json, timing_json, diff, is_archived, created_at, sources_json, routed_skill,
                    memory_notes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    turn_index,
                    message.role,
                    message.content,
                    message.thinking,
                    message.thinking_tokens,
                    tool_calls_json,
                    message.tool_call_id,
                    message.name,
                    message.model_id,
                    message.skill_note,
                    json.dumps([a.model_dump() for a in message.attachments], ensure_ascii=False),
                    message.timing.model_dump_json() if message.timing else None,
                    message.diff,
                    message.created_at,
                    json.dumps([s.model_dump() for s in message.sources], ensure_ascii=False),
                    message.routed_skill,
                    json.dumps([n.to_store() for n in message.memory_notes], ensure_ascii=False),
                ),
            )
            await conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (utc_now_iso(), session_id),
            )
        return int(cursor.lastrowid or 0)

    @staticmethod
    def _row_to_stored_message(row: aiosqlite.Row, *, use_compact: bool = False) -> StoredMessage:
        raw_calls = json.loads(row["tool_calls_json"] or "[]")
        compact = (
            str(row["compact_content"])
            if use_compact and "compact_content" in row.keys() and row["compact_content"]
            else ""
        )
        msg = ChatMessage(
            role=row["role"],
            content=compact or row["content"],
            thinking=row["thinking"],
            thinking_tokens=(
                int(row["thinking_tokens"])
                if "thinking_tokens" in row.keys() and row["thinking_tokens"] is not None
                else None
            ),
            tool_calls=[ToolCall.model_validate(tc) for tc in raw_calls],
            tool_call_id=row["tool_call_id"],
            name=row["tool_name"],
            model_id=row["model_id"],
            skill_note=row["skill_note"] if "skill_note" in row.keys() and row["skill_note"] else "",
            attachments=[Attachment.model_validate(a) for a in json.loads(row["attachments_json"])],
            timing=(
                AnswerTiming.model_validate_json(row["timing_json"]) if row["timing_json"] else None
            ),
            diff=row["diff"],
            sources=[DocumentSource.model_validate(s) for s in json.loads(row["sources_json"])],
            routed_skill=(
                row["routed_skill"]
                if "routed_skill" in row.keys() and row["routed_skill"]
                else ""
            ),
            memory_notes=[MemoryNote.model_validate(n) for n in json.loads(row["memory_notes_json"])],
            created_at=row["created_at"],
        )
        return StoredMessage(
            id=int(row["id"]),
            session_id=str(row["session_id"]),
            turn_index=int(row["turn_index"]),
            message=msg,
            is_archived=bool(row["is_archived"]),
        )

    async def get_active_messages(self, session_id: str, *, use_compact: bool = True) -> list[ChatMessage]:
        """Load non-archived messages in chronological order."""
        turns = await self.get_active_turns(session_id, use_compact=use_compact)
        return [item.message for item in turns]

    async def get_active_turns(
        self, session_id: str, *, use_compact: bool = True
    ) -> list[StoredMessage]:
        """Load non-archived StoredMessage rows (retaining DB id and turn_index)."""
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT * FROM messages
            WHERE session_id = ? AND is_archived = 0
            ORDER BY id ASC
            """,
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [self._row_to_stored_message(r, use_compact=use_compact) for r in rows]

    async def set_message_compact_content(
        self, session_id: str, message_id: int, compact_content: str
    ) -> None:
        """Store compact offloaded stub for an oversized message without modifying raw `content`."""
        async with self._tx() as conn:
            await conn.execute(
                "UPDATE messages SET compact_content = ? WHERE session_id = ? AND id = ?",
                (compact_content, session_id, message_id),
            )

    async def get_all_messages(
        self, session_id: str, *, include_archived: bool = True
    ) -> list[StoredMessage]:
        """Return lossless session scrollback across rollover boundaries."""
        conn = self._require_conn()
        if include_archived:
            sql = "SELECT * FROM messages WHERE session_id = ? ORDER BY id ASC"
            params: tuple[object, ...] = (session_id,)
        else:
            sql = "SELECT * FROM messages WHERE session_id = ? AND is_archived = 0 ORDER BY id ASC"
            params = (session_id,)
        async with conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [self._row_to_stored_message(r) for r in rows]

    async def rewind_to(self, session_id: str, message_id: int) -> int:
        """Delete a user message and everything after it. Returns how many were deleted.

        Raises KeyError unless it is a user message that is still part of the live context.
        """
        async with self._tx() as conn:
            async with conn.execute(
                "SELECT turn_index FROM messages WHERE id = ? AND session_id = ? AND role = 'user' AND is_archived = 0",
                (message_id, session_id),
            ) as cur:
                row = await cur.fetchone()
                if row is None:
                    raise KeyError(message_id)
            await conn.execute(
                "DELETE FROM doc_fts WHERE session_id = ? AND CAST(turn_index AS INTEGER) >= ?",
                (session_id, row["turn_index"]),
            )
            await conn.execute(
                "DELETE FROM check_results WHERE session_id = ? AND turn_index >= ?", (session_id, row["turn_index"])
            )
            cur = await conn.execute(
                "DELETE FROM messages WHERE session_id = ? AND id >= ?", (session_id, message_id)
            )
        return cur.rowcount

    async def fork_session(
        self,
        session_id: str,
        up_to_message_id: int,
        *,
        title: str = "",
        new_session_id: str | None = None,
        new_attachments_dir: Path | None = None,
    ) -> tuple[SessionInfo, list[StoredMessage], list[str]]:
        """Branch a session from a non-archived message, copying history and doc_fts rows.

        Returns `(new_session, copied_messages, referenced_attachment_ids)`.
        """
        now = utc_now_iso()
        new_id = new_session_id or f"s_{uuid.uuid4().hex[:10]}"
        copied_rows: list[StoredMessage] = []
        attachment_ids: list[str] = []
        seen_attachments: set[str] = set()
        async with self._tx() as conn:
            async with conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)) as cur:
                parent = await cur.fetchone()
            if parent is None:
                raise KeyError(f"Unknown session: {session_id}")
            async with conn.execute(
                "SELECT id, turn_index FROM messages WHERE id = ? AND session_id = ? AND is_archived = 0",
                (up_to_message_id, session_id),
            ) as cur:
                anchor = await cur.fetchone()
            if anchor is None:
                raise KeyError(up_to_message_id)
            async with conn.execute(
                "SELECT * FROM messages WHERE session_id = ? AND is_archived = 0 AND id <= ? ORDER BY id ASC",
                (session_id, up_to_message_id),
            ) as cur:
                rows = await cur.fetchall()
            branch_title = title.strip()[:120] or f"{parent['title']} (branch)"[:120]
            chat_only = 1 if (parent["chat_only"] or parent["research"]) else 0
            await conn.execute(
                """
                INSERT INTO sessions (
                    id, workspace_root, title, provider, active_model_id,
                    web_enabled, shell_enabled, chat_only, terminal_mode, reasoning_mode,
                    reasoning_level, preserve_thinking, rollover_mode, active_handoff_note,
                    compressed_summary, compressed_summary_mode, compressed_summary_updated_at,
                    last_prompt_tokens, last_prefix_hash, last_prefix_len,
                    parent_session_id, forked_from_message_id, created_at, updated_at, research
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, 0, '', 0, ?, ?, ?, ?, 0)
                """,
                (
                    new_id,
                    parent["workspace_root"],
                    branch_title,
                    parent["provider"],
                    parent["active_model_id"],
                    int(parent["web_enabled"]),
                    int(parent["shell_enabled"] if "shell_enabled" in parent.keys() and parent["shell_enabled"] is not None else 0),
                    chat_only,
                    parent["terminal_mode"],
                    parent["reasoning_mode"],
                    parent["reasoning_level"] if "reasoning_level" in parent.keys() and parent["reasoning_level"] is not None else "",
                    int(parent["preserve_thinking"] if "preserve_thinking" in parent.keys() and parent["preserve_thinking"] is not None else 0),
                    parent["rollover_mode"] if "rollover_mode" in parent.keys() and parent["rollover_mode"] else "auto",
                    parent["compressed_summary"] if "compressed_summary" in parent.keys() and parent["compressed_summary"] else "",
                    parent["compressed_summary_mode"] if "compressed_summary_mode" in parent.keys() and parent["compressed_summary_mode"] else "",
                    parent["compressed_summary_updated_at"] if "compressed_summary_updated_at" in parent.keys() and parent["compressed_summary_updated_at"] else "",
                    session_id,
                    int(up_to_message_id),
                    now,
                    now,
                ),
            )
            if strategy := _strategy(parent["auto_rollover_strategy"] if "auto_rollover_strategy" in parent.keys() else ""):
                await conn.execute("UPDATE sessions SET auto_rollover_strategy = ? WHERE id = ?", (strategy, new_id))
            max_turn = 0
            for row in rows:
                turn_index = int(row["turn_index"])
                if turn_index > max_turn:
                    max_turn = turn_index
                raw_atts = json.loads(row["attachments_json"] or "[]")
                for att in raw_atts:
                    att_id = str(att.get("id") or "")
                    if att_id and att_id not in seen_attachments:
                        seen_attachments.add(att_id)
                        attachment_ids.append(att_id)
                    if new_attachments_dir is not None and att_id:
                        att["path"] = str(new_attachments_dir / att_id)
                atts_json = json.dumps(raw_atts, ensure_ascii=False)
                routed_skill = row["routed_skill"] if "routed_skill" in row.keys() and row["routed_skill"] else ""
                compact_content = row["compact_content"] if "compact_content" in row.keys() and row["compact_content"] else ""
                cur = await conn.execute(
                    """
                    INSERT INTO messages (
                        session_id, turn_index, role, content, thinking, thinking_tokens,
                        tool_calls_json, tool_call_id, tool_name, model_id,
                        skill_note, attachments_json, timing_json, diff, is_archived,
                        created_at, sources_json, routed_skill, compact_content, memory_notes_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id,
                        turn_index,
                        row["role"],
                        row["content"],
                        row["thinking"],
                        row["thinking_tokens"],
                        row["tool_calls_json"],
                        row["tool_call_id"],
                        row["tool_name"],
                        row["model_id"],
                        row["skill_note"],
                        atts_json,
                        row["timing_json"],
                        row["diff"],
                        row["created_at"],
                        row["sources_json"],
                        routed_skill,
                        compact_content,
                        row["memory_notes_json"],
                    ),
                )
                msg = ChatMessage(
                    role=row["role"],
                    content=row["content"],
                    thinking=row["thinking"],
                    thinking_tokens=int(row["thinking_tokens"]) if row["thinking_tokens"] is not None else None,
                    tool_calls=[ToolCall.model_validate(tc) for tc in json.loads(row["tool_calls_json"] or "[]")],
                    tool_call_id=row["tool_call_id"],
                    name=row["tool_name"],
                    model_id=row["model_id"],
                    skill_note=row["skill_note"] or "",
                    attachments=[Attachment.model_validate(a) for a in raw_atts],
                    timing=AnswerTiming.model_validate_json(row["timing_json"]) if row["timing_json"] else None,
                    diff=row["diff"],
                    sources=[DocumentSource.model_validate(s) for s in json.loads(row["sources_json"] or "[]")],
                    routed_skill=routed_skill,
                    memory_notes=[MemoryNote.model_validate(n) for n in json.loads(row["memory_notes_json"])],
                    created_at=row["created_at"],
                )
                copied_rows.append(
                    StoredMessage(id=int(cur.lastrowid or 0), session_id=new_id, turn_index=turn_index, message=msg, is_archived=False)
                )
            async with conn.execute(
                "SELECT doc_id, turn_index, passage, place, content FROM doc_fts WHERE session_id = ? AND CAST(turn_index AS INTEGER) <= ?",
                (session_id, max_turn),
            ) as cur:
                doc_rows = await cur.fetchall()
            if doc_rows:
                await conn.executemany(
                    "INSERT INTO doc_fts (session_id, doc_id, turn_index, passage, place, content) VALUES (?, ?, ?, ?, ?, ?)",
                    [(new_id, r["doc_id"], r["turn_index"], r["passage"], r["place"], r["content"]) for r in doc_rows],
                )
            async with conn.execute(_SESSIONS + " WHERE id = ?", (new_id,)) as cur:
                created_row = await cur.fetchone()
        return self._row_to_session(created_row), copied_rows, attachment_ids

    async def search_messages(self, query: str, limit: int = 40) -> list[tuple[str, str]]:
        """Find chats whose messages contain `query`: `(session_id, message)`, newest first."""
        conn = self._require_conn()
        escaped = re.sub(r"([!%_])", r"!\1", query)
        async with conn.execute(
            """
            SELECT session_id, content, MAX(id) AS newest FROM messages
            WHERE role IN ('user', 'assistant') AND content LIKE ? ESCAPE '!'
            GROUP BY session_id ORDER BY newest DESC LIMIT ?
            """,
            (f"%{escaped}%", limit),
        ) as cur:
            return [(str(row["session_id"]), str(row["content"])) for row in await cur.fetchall()]

    async def mark_messages_archived(
        self, session_id: str, message_ids: list[int]
    ) -> None:
        """Mark archived message row IDs so they leave the hot LLM prompt."""
        if not message_ids:
            return
        placeholders = ",".join("?" for _ in message_ids)
        async with self._tx() as conn:
            await conn.execute(
                f"UPDATE messages SET is_archived = 1 WHERE session_id = ? AND id IN ({placeholders})",
                (session_id, *message_ids),
            )

    async def next_archive_sequence(
        self, session_id: str, kind: str = "rollover"
    ) -> int:
        """Compute next monotonic archive chunk or checkpoint sequence number."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT COUNT(*) AS cnt FROM archive_chunks WHERE session_id = ? AND kind = ?",
            (session_id, kind),
        ) as cur:
            row = await cur.fetchone()
        return int(row["cnt"]) + 1 if row else 1

    async def save_archive_chunk(
        self, chunk: ArchiveChunkRecord
    ) -> ArchiveChunkRecord:
        """Persist archive/checkpoint manifest metadata in SQLite."""
        meta_json = json.dumps(chunk.metadata, ensure_ascii=False)
        async with self._tx() as conn:
            cur = await conn.execute(
                """
                INSERT OR REPLACE INTO archive_chunks (
                    session_id, chunk_name, kind, turn_start, turn_end,
                    file_path, line_count, summary, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.session_id,
                    chunk.chunk_name,
                    chunk.kind,
                    chunk.turn_start,
                    chunk.turn_end,
                    chunk.file_path,
                    chunk.line_count,
                    chunk.summary,
                    meta_json,
                    chunk.created_at,
                ),
            )
        return chunk.model_copy(update={"id": int(cur.lastrowid or 0)})

    async def add_shortening(
        self, session_id: str, *, kind: str, tokens_before: int, tokens_after: int, automatic: bool, chunk_name: str = "",
        summary_use: SummaryUse | None = None,
    ) -> None:
        """Keep how a chat was shortened, how large it was before and after, and what a model took to sum it up."""
        async with self._tx() as conn:
            await conn.execute(
                "INSERT INTO shortenings (session_id, kind, tokens_before, tokens_after, automatic, chunk_name, created_at,"
                " summary_use) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id, kind, tokens_before, tokens_after, int(automatic), chunk_name, utc_now_iso(),
                    summary_use.model_dump_json() if summary_use else "",
                ),
            )

    async def shortenings(self, session_id: str) -> list[dict[str, Any]]:
        """Return every time a chat was shortened, the oldest first."""
        async with self._require_conn().execute(
            "SELECT kind, tokens_before, tokens_after, automatic, chunk_name, created_at, summary_use FROM shortenings"
            " WHERE session_id = ? ORDER BY id",
            (session_id,),
        ) as cur:
            return [
                {
                    **dict(row),
                    "automatic": bool(row["automatic"]),
                    "summary_use": SummaryUse.model_validate_json(row["summary_use"]) if row["summary_use"] else None,
                }
                for row in await cur.fetchall()
            ]

    async def list_archive_chunks(
        self, session_id: str
    ) -> list[ArchiveChunkRecord]:
        """List archived chunks and checkpoints for a session chronologically."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM archive_chunks WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        out: list[ArchiveChunkRecord] = []
        for r in rows:
            out.append(
                ArchiveChunkRecord(
                    id=int(r["id"]),
                    session_id=str(r["session_id"]),
                    chunk_name=str(r["chunk_name"]),
                    kind=r["kind"],
                    turn_start=int(r["turn_start"]),
                    turn_end=int(r["turn_end"]),
                    file_path=str(r["file_path"]),
                    line_count=int(r["line_count"]),
                    summary=str(r["summary"]),
                    metadata=json.loads(r["metadata_json"] or "{}"),
                    created_at=str(r["created_at"]),
                )
            )
        if out:
            await self._add_words(conn, session_id, out)
        return out

    @staticmethod
    async def _add_words(conn: aiosqlite.Connection, session_id: str, chunks: list[ArchiveChunkRecord]) -> None:
        """Give each part of the archive what the user wrote in it, word for word."""
        whole = [c for c in chunks if c.kind != "offload"]
        async with conn.execute(
            "SELECT turn_index, content FROM messages WHERE session_id = ? AND is_archived = 1 AND role = 'user'"
            " AND COALESCE(tool_name, '') = '' ORDER BY id",
            (session_id,),
        ) as cur:
            for row in await cur.fetchall():
                turn = int(row["turn_index"])
                if home := next((c for c in whole if c.turn_start <= turn <= c.turn_end), None):
                    home.said.append((turn, str(row["content"])))

    async def index_archive_lines(
        self,
        session_id: str,
        chunk_name: str,
        file_path: str,
        entries: list[tuple[int, int, str, str]],
    ) -> None:
        """Index archived chunk lines `(line_no, turn_index, role, text)` into FTS5."""
        rows = [
            (session_id, chunk_name, file_path, int(ln), int(turn_idx), role, text)
            for ln, turn_idx, role, text in entries
            if text.strip()
        ]
        async with self._tx() as conn:
            await conn.execute(
                "DELETE FROM turns_fts WHERE session_id = ? AND chunk_name = ?",
                (session_id, chunk_name),
            )
            if rows:
                await conn.executemany(
                    """
                    INSERT INTO turns_fts (
                        session_id, chunk_name, file_path, line_no,
                        turn_index, role, content
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

    async def forget_archive_lines(self, session_id: str, from_turn: int) -> None:
        """Let the search no longer find what was put away from a message on. The files stay."""
        async with self._tx() as conn:
            await conn.execute(
                "DELETE FROM turns_fts WHERE session_id = ? AND CAST(turn_index AS INTEGER) >= ?",
                (session_id, from_turn),
            )

    async def search_archive_fts(
        self,
        session_id: str | None,
        query: str,
        *,
        limit: int = 20,
        path_prefix: str | None = None,
    ) -> list[FtsHit]:
        """Rank archived line matches via SQLite FTS5 (`AND` first, `OR` fallback)."""
        exprs = build_fts_queries(query)
        if not exprs:
            return []
        conn = self._require_conn()

        for expr in exprs:
            clauses = ["turns_fts MATCH ?"]
            params: list[object] = [expr]
            if session_id:
                clauses.append("session_id = ?")
                params.append(session_id)
            if path_prefix:
                clauses.append("file_path LIKE ?")
                params.append(f"{path_prefix.rstrip('/')}%")

            where = " AND ".join(clauses)
            params.append(int(limit))
            async with conn.execute(
                f"""
                SELECT chunk_name, file_path, line_no, turn_index, role,
                       snippet(turns_fts, 6, '', '', '…', 40) AS excerpt, bm25(turns_fts) AS rank_score
                FROM turns_fts
                WHERE {where}
                ORDER BY rank_score ASC
                LIMIT ?
                """,
                tuple(params),
            ) as cur:
                rows = await cur.fetchall()
            if rows:
                return [
                    FtsHit(
                        chunk_name=str(r["chunk_name"]),
                        file_path=str(r["file_path"]),
                        line_no=int(r["line_no"]),
                        turn_index=int(r["turn_index"]),
                        role=str(r["role"]),
                        snippet=str(r["excerpt"]).strip()[:400],
                        score=float(r["rank_score"]),
                    )
                    for r in rows
                ]
        return []

    async def index_document(
        self, session_id: str, doc_id: str, turn_index: int, passages: list[tuple[str, str]]
    ) -> None:
        """Keep the passages `(place, text)` of an attached file for the search."""
        async with self._tx() as conn:
            await conn.execute("DELETE FROM doc_fts WHERE session_id = ? AND doc_id = ?", (session_id, doc_id))
            await conn.executemany(
                "INSERT INTO doc_fts (session_id, doc_id, turn_index, passage, place, content) VALUES (?, ?, ?, ?, ?, ?)",
                [(session_id, doc_id, turn_index, n, place, text) for n, (place, text) in enumerate(passages)],
            )

    async def document_passages(self, session_id: str, doc_id: str) -> list[tuple[str, str]]:
        """Return the passages of an attached file in their order."""
        async with self._require_conn().execute(
            "SELECT place, content FROM doc_fts WHERE session_id = ? AND doc_id = ? ORDER BY CAST(passage AS INTEGER)",
            (session_id, doc_id),
        ) as cur:
            return [(str(r["place"]), str(r["content"])) for r in await cur.fetchall()]

    async def search_documents(self, session_id: str, doc_ids: list[str], query: str) -> list[tuple[str, int]]:
        """Return `(document, passage)` of what fits an FTS5 query, the best first."""
        marks = ",".join("?" for _ in doc_ids)
        async with self._require_conn().execute(
            f"SELECT doc_id, passage FROM doc_fts WHERE doc_fts MATCH ? AND session_id = ? "
            f"AND doc_id IN ({marks}) ORDER BY bm25(doc_fts) LIMIT 60",
            (query, session_id, *doc_ids),
        ) as cur:
            return [(str(r["doc_id"]), int(r["passage"])) for r in await cur.fetchall()]

    async def set_note(self, message_id: int, note: str, sources: list[DocumentSource]) -> None:
        """Change what the app adds to a user's message for the model."""
        async with self._tx() as conn:
            await conn.execute(
                "UPDATE messages SET skill_note = ?, sources_json = ? WHERE id = ?",
                (note, json.dumps([s.model_dump() for s in sources], ensure_ascii=False), message_id),
            )

    async def next_turn_index(self, session_id: str) -> int:
        """Compute next integer turn index for a session."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT COALESCE(MAX(turn_index), 0) AS max_turn FROM messages WHERE session_id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        return int(row["max_turn"]) + 1 if row else 1

    async def next_step_number(self, session_id: str) -> int:
        """Compute next monotonic step number for WORKLOG tracking."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT COALESCE(MAX(step_number), 0) AS max_step FROM steps WHERE session_id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        return int(row["max_step"]) + 1 if row else 1

    async def append_step(self, session_id: str, step: StepRecord) -> None:
        """Record an executed step in SQLite alongside WORKLOG.md."""
        async with self._tx() as conn:
            await conn.execute(
                """
                INSERT INTO steps (
                    session_id, step_number, model_id, intent, action,
                    target, status, mistake_diagnosis, error_snippet,
                    scratch_log_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    step.step_number,
                    step.model_id,
                    step.intent,
                    step.action,
                    step.target,
                    step.status,
                    step.mistake_diagnosis,
                    step.error_snippet,
                    step.scratch_log_path,
                    step.timestamp,
                ),
            )

    async def get_all_steps(self, session_id: str) -> list[StepRecord]:
        """Return every step of a session, the oldest first."""
        return await self.get_recent_steps(session_id, limit=-1)  # in SQLite, no limit

    async def get_recent_steps(
        self, session_id: str, limit: int = 8
    ) -> list[StepRecord]:
        """Return latest steps in chronological order for handoff context."""
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM steps WHERE session_id = ?
                ORDER BY step_number DESC LIMIT ?
            ) sub ORDER BY step_number ASC
            """,
            (session_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [
            StepRecord(
                step_number=r["step_number"],
                timestamp=r["created_at"],
                model_id=r["model_id"],
                intent=r["intent"],
                action=r["action"],
                target=r["target"],
                status=r["status"],
                mistake_diagnosis=r["mistake_diagnosis"],
                error_snippet=r["error_snippet"],
                scratch_log_path=r["scratch_log_path"],
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_session(row: aiosqlite.Row) -> SessionInfo:
        return SessionInfo(
            id=row["id"],
            workspace_root=row["workspace_root"],
            title=row["title"],
            provider=_known(ProviderType, row["provider"], ProviderType.LLAMA_CPP),
            active_model_id=row["active_model_id"],
            online_context_length=row["online_context_length"] if "online_context_length" in row.keys() else None,
            web_enabled=bool(row["web_enabled"]),
            shell_enabled=bool(
                row["shell_enabled"]
                if "shell_enabled" in row.keys() and row["shell_enabled"] is not None
                else 0
            ),
            chat_only=bool(
                row["chat_only"]
                if "chat_only" in row.keys() and row["chat_only"] is not None
                else 0
            ),
            research=bool(row["research"]),
            terminal_mode=_known(TerminalMode, row["terminal_mode"], TerminalMode.BASIC),
            reasoning_mode=_known(ReasoningMode, row["reasoning_mode"], ReasoningMode.FAST),
            reasoning_level=(
                row["reasoning_level"]
                if "reasoning_level" in row.keys() and row["reasoning_level"] is not None
                else ""
            ),
            preserve_thinking=bool(
                row["preserve_thinking"]
                if "preserve_thinking" in row.keys() and row["preserve_thinking"] is not None
                else 0
            ),
            rollover_mode=_known(RolloverMode, row["rollover_mode"] if "rollover_mode" in row.keys() else "", RolloverMode.AUTO),
            auto_rollover_strategy=_strategy(row["auto_rollover_strategy"] if "auto_rollover_strategy" in row.keys() else ""),
            active_handoff_note=(
                row["active_handoff_note"]
                if "active_handoff_note" in row.keys() and row["active_handoff_note"]
                else ""
            ),
            compressed_summary=(
                str(row["compressed_summary"])
                if "compressed_summary" in row.keys() and row["compressed_summary"]
                else ""
            ),
            compressed_summary_mode=(
                str(row["compressed_summary_mode"])  # type: ignore[arg-type]
                if "compressed_summary_mode" in row.keys()
                and row["compressed_summary_mode"] in ("fast", "llm")
                else ""
            ),
            compressed_summary_updated_at=(
                str(row["compressed_summary_updated_at"])
                if "compressed_summary_updated_at" in row.keys() and row["compressed_summary_updated_at"]
                else ""
            ),
            last_prompt_tokens=row["last_prompt_tokens"],
            last_prefix_hash=row["last_prefix_hash"],
            last_prefix_len=row["last_prefix_len"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            pinned=bool(row["pinned"]),
            parent_session_id=(
                row["parent_session_id"]
                if "parent_session_id" in row.keys() and row["parent_session_id"]
                else ""
            ),
            forked_from_message_id=(
                int(row["forked_from_message_id"])
                if "forked_from_message_id" in row.keys() and row["forked_from_message_id"] is not None
                else None
            ),
            space_id=(
                str(row["space_id"])
                if "space_id" in row.keys() and row["space_id"] is not None
                else ""
            ),
            worktree_branch=(
                str(row["worktree_branch"])
                if "worktree_branch" in row.keys() and row["worktree_branch"] is not None
                else ""
            ),
            worktree_base_root=(
                str(row["worktree_base_root"])
                if "worktree_base_root" in row.keys() and row["worktree_base_root"] is not None
                else ""
            ),
            data_analysis_enabled=bool(
                row["data_analysis_enabled"]
                if "data_analysis_enabled" in row.keys() and row["data_analysis_enabled"] is not None
                else 0
            ),
        )

    # ---------------------------------------------------------------- cross-chat memory

    @staticmethod
    def _memory_links(
        files: list[str] | None, symbols: list[str] | None, file_hashes: dict[str, str] | None
    ) -> tuple[str | None, str | None, str | None]:
        """The links of a memory as stored. None keeps what the row has."""
        return (
            None if files is None else json.dumps(list(dict.fromkeys(files))),
            None if symbols is None else json.dumps(list(dict.fromkeys(symbols))),
            None if file_hashes is None else json.dumps(dict(file_hashes), sort_keys=True),
        )

    @staticmethod
    def _memory_kind(category: str) -> tuple[str, str]:
        """A category as stored: one of the four that 0.9.3 can read, and the newer kind beside it."""
        return (category, "") if category in ("preference", "fact", "setup", "decision") else ("fact", category)

    @staticmethod
    def _memory_fts_text(content: str, files_json: str, symbols_json: str) -> str:
        """What the search finds a memory by: its text, and the names of its files and symbols."""
        try:
            files = [str(f) for f in json.loads(files_json or "[]")]
            symbols = [str(s) for s in json.loads(symbols_json or "[]")]
        except (TypeError, ValueError):
            files, symbols = [], []
        names = [Path(f).stem for f in files] + symbols
        return " ".join([content, *names]) if names else content

    async def _index_memory(self, conn: aiosqlite.Connection, mem_id: int) -> dict[str, object] | None:
        """Write the search row of a memory again, and return the memory."""
        async with conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)) as cur:
            row = await cur.fetchone()
        await conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (mem_id,))
        if row is None:
            return None
        await conn.execute(
            "INSERT INTO memories_fts (memory_id, scope, content) VALUES (?, ?, ?)",
            (
                mem_id,
                str(row["scope"]),
                self._memory_fts_text(str(row["content"]), str(row["files_json"]), str(row["symbols_json"])),
            ),
        )
        return dict(row)

    async def upsert_memory(
        self,
        *,
        content: str,
        scope: str = "global",
        category: str = "fact",
        source_session_id: str = "",
        pinned: bool = False,
        files: list[str] | None = None,
        symbols: list[str] | None = None,
        file_hashes: dict[str, str] | None = None,
        author: str = "",
    ) -> dict[str, object]:
        """Insert a memory entry (deduplicated by scope + normalized content).

        New links replace the old ones, and the memory is then current again. Without links the old ones stay.
        What the user wrote stays theirs, also when a model (`author`) says the same.
        The row it returns has the one that stood there before as "replaced".
        """
        category, kind = self._memory_kind(category)
        cleaned = " ".join(content.strip().split())
        key = cleaned.lower()
        now = utc_now_iso()
        files_json, symbols_json, hashes_json = self._memory_links(files, symbols, file_hashes)
        linked = files is not None or symbols is not None or file_hashes is not None
        async with self._tx() as conn:
            async with conn.execute(
                "SELECT * FROM memories WHERE scope = ? AND content_key = ?",
                (scope, key),
            ) as cur:
                existing = await cur.fetchone()
            if existing is not None:
                mem_id = int(existing["id"])
                new_pinned = int(pinned or bool(existing["pinned"]))
                await conn.execute(
                    """
                    UPDATE memories SET category = ?, kind = ?, author = ?, content = ?, pinned = ?, updated_at = ?,
                        files_json = ?, symbols_json = ?, file_hashes_json = ?, stale = ?
                    WHERE id = ?
                    """,
                    (
                        category,
                        kind,
                        author and existing["author"],
                        cleaned,
                        new_pinned,
                        now,
                        files_json if files_json is not None else existing["files_json"],
                        symbols_json if symbols_json is not None else existing["symbols_json"],
                        hashes_json if hashes_json is not None else existing["file_hashes_json"],
                        0 if linked else int(existing["stale"]),
                        mem_id,
                    ),
                )
            else:
                cur = await conn.execute(
                    """
                    INSERT INTO memories (scope, category, content, content_key, source_session_id, pinned, created_at, updated_at,
                        files_json, symbols_json, file_hashes_json, kind, author)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        scope,
                        category,
                        cleaned,
                        key,
                        source_session_id,
                        int(pinned),
                        now,
                        now,
                        files_json or "[]",
                        symbols_json or "[]",
                        hashes_json or "{}",
                        kind,
                        author,
                    ),
                )
                mem_id = int(cur.lastrowid or 0)
            row = await self._index_memory(conn, mem_id) or {"id": mem_id, "scope": scope, "category": category, "content": cleaned}
        return {**row, "replaced": dict(existing) if existing is not None else None}

    async def list_memories(
        self,
        *,
        scopes: list[str] | None = None,
        query: str = "",
        pinned_only: bool = False,
        limit: int = 100,
        stale_only: bool = False,
        linked_only: bool = False,
    ) -> list[dict[str, object]]:
        """List memories, optionally filtered by scope, pinned flag, or substring search. The user's own come first."""
        clauses: list[str] = []
        params: list[object] = []
        if scopes:
            marks = ",".join("?" for _ in scopes)
            clauses.append(f"scope IN ({marks})")
            params.extend(scopes)
        if pinned_only:
            clauses.append("pinned = 1")
        if stale_only:
            clauses.append("stale = 1")
        if linked_only:
            clauses.append("(files_json != '[]' OR file_hashes_json != '{}')")
        if query.strip():
            clauses.append("LOWER(content) LIKE ?")
            params.append(f"%{query.strip().lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        async with self._require_conn().execute(
            f"SELECT * FROM memories {where} ORDER BY pinned DESC, author = 'model', updated_at DESC LIMIT ?",
            tuple(params),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def search_memories_fts(
        self, scopes: list[str], fts_query: str, *, limit: int = 5, include_pinned: bool = False
    ) -> list[dict[str, object]]:
        """Retrieve relevant memories matching an FTS5 query across active scopes, stale ones as well."""
        if not scopes or not fts_query.strip():
            return []
        marks = ",".join("?" for _ in scopes)
        pinned = "" if include_pinned else "AND m.pinned = 0"
        async with self._require_conn().execute(
            f"""
            SELECT m.*
            FROM memories_fts f
            JOIN memories m ON m.id = CAST(f.memory_id AS INTEGER)
            WHERE memories_fts MATCH ? AND f.scope IN ({marks}) {pinned}
            ORDER BY bm25(memories_fts) ASC
            LIMIT ?
            """,
            (fts_query, *scopes, int(limit)),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def update_memory(
        self,
        memory_id: int,
        *,
        content: str | None = None,
        category: str | None = None,
        pinned: bool | None = None,
        scope: str | None = None,
        files: list[str] | None = None,
        symbols: list[str] | None = None,
        file_hashes: dict[str, str] | None = None,
        stale: bool | None = None,
    ) -> dict[str, object] | None:
        """Edit an existing memory row and keep memories_fts in sync. A new text is the user's own.

        The row it returns has the one that stood there before as "replaced".
        """
        files_json, symbols_json, hashes_json = self._memory_links(files, symbols, file_hashes)
        async with self._tx() as conn:
            async with conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)) as cur:
                existing = await cur.fetchone()
            if existing is None:
                return None
            new_content = " ".join(content.strip().split()) if content is not None else str(existing["content"])
            new_cat, new_kind = (
                self._memory_kind(category) if category is not None else (str(existing["category"]), str(existing["kind"]))
            )
            new_author = str(existing["author"]) if new_content == existing["content"] else ""
            new_pinned = int(pinned) if pinned is not None else int(existing["pinned"])
            new_scope = scope if scope is not None else str(existing["scope"])
            new_stale = int(stale) if stale is not None else int(existing["stale"])
            now = utc_now_iso()
            async with conn.execute(
                "SELECT 1 FROM memories WHERE content_key = ? AND scope = ? AND id != ?", (new_content.lower(), new_scope, memory_id)
            ) as cur:
                if await cur.fetchone():
                    raise SameMemory("There is a memory with this text already.")
            await conn.execute(
                """
                UPDATE memories
                SET scope = ?, category = ?, kind = ?, author = ?, content = ?, content_key = ?, pinned = ?, updated_at = ?,
                    files_json = ?, symbols_json = ?, file_hashes_json = ?, stale = ?
                WHERE id = ?
                """,
                (
                    new_scope,
                    new_cat,
                    new_kind,
                    new_author,
                    new_content,
                    new_content.lower(),
                    new_pinned,
                    now,
                    files_json if files_json is not None else existing["files_json"],
                    symbols_json if symbols_json is not None else existing["symbols_json"],
                    hashes_json if hashes_json is not None else existing["file_hashes_json"],
                    new_stale,
                    memory_id,
                ),
            )
            return {**(await self._index_memory(conn, memory_id) or {}), "replaced": dict(existing)}

    async def get_memory(self, memory_id: int) -> dict[str, object] | None:
        """One memory row by ID, or None."""
        async with self._require_conn().execute("SELECT * FROM memories WHERE id = ?", (memory_id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    async def mark_memories_stale(self, stale_ids: list[int], current_ids: list[int] | None = None) -> None:
        """Mark memories whose files changed as stale, and those whose files are back as current. Nothing is deleted."""
        async with self._tx() as conn:
            for ids, flag in ((stale_ids, 1), (current_ids or [], 0)):
                if ids:
                    marks = ",".join("?" for _ in ids)
                    await conn.execute(f"UPDATE memories SET stale = ? WHERE id IN ({marks})", (flag, *ids))

    async def note_memories_used(self, ids: list[int]) -> None:
        """Remember that the model was given these memories now, so that `trim_repairs` keeps them longer."""
        async with self._tx() as conn:
            marks = ",".join("?" for _ in ids)
            await conn.execute(f"UPDATE memories SET last_used = ? WHERE id IN ({marks})", (utc_now_iso(), *ids))

    async def note_memories_told(self, told: dict[int, str]) -> None:
        """Remember what the files of pinned memories were like when the user was told that they changed."""
        async with self._tx() as conn:
            await conn.executemany("UPDATE memories SET told = ? WHERE id = ?", [(state, i) for i, state in told.items()])

    async def put_memories_back(self, memory_id: int, before: list[dict[str, Any]]) -> None:
        """Take out one memory, and bring back the rows that it replaced, unless there is a memory with their text by now."""
        async with self._tx() as conn:
            await conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
            await conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            async with conn.execute("PRAGMA table_info(memories)") as cur:
                known = {r["name"] for r in await cur.fetchall()}
            for row in before:
                columns = [c for c in row if c in known]
                cur = await conn.execute(
                    f"INSERT OR IGNORE INTO memories ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                    tuple(row[c] for c in columns),
                )
                if cur.rowcount > 0:
                    await self._index_memory(conn, int(row["id"]))

    # The lines about memories below a message (`MemoryNote`)

    async def _memory_notes_of(self, conn: aiosqlite.Connection, message_id: int) -> list[MemoryNote]:
        async with conn.execute("SELECT memory_notes_json FROM messages WHERE id = ?", (message_id,)) as cur:
            row = await cur.fetchone()
        return [MemoryNote.model_validate(n) for n in json.loads(row["memory_notes_json"])] if row is not None else []

    @staticmethod
    async def _set_memory_notes(conn: aiosqlite.Connection, message_id: int, notes: list[MemoryNote]) -> None:
        stored = json.dumps([n.to_store() for n in notes], ensure_ascii=False)
        await conn.execute("UPDATE messages SET memory_notes_json = ? WHERE id = ?", (stored, message_id))

    async def memory_note(self, message_id: int, memory_id: int) -> MemoryNote | None:
        """What a message says about a memory, or None when the user has answered it already."""
        notes = await self._memory_notes_of(self._require_conn(), message_id)
        return next((n for n in notes if n.memory_id == memory_id), None)

    async def says_memory(self, session_id: str, memory_id: int) -> bool:
        """Whether a message of the chat has a line about this memory."""
        sql = "SELECT 1 FROM messages WHERE session_id = ? AND memory_notes_json LIKE ? LIMIT 1"
        async with self._require_conn().execute(sql, (session_id, f'%"memory_id": {memory_id},%')) as cur:
            return await cur.fetchone() is not None

    async def add_memory_notes(self, session_id: str, notes: list[MemoryNote]) -> int:
        """Put lines about memories below the last answer of a chat. Returns the ID of that message, or 0 without one."""
        async with self._tx() as conn:
            async with conn.execute(
                "SELECT id FROM messages WHERE session_id = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1", (session_id,)
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return 0
            await self._set_memory_notes(conn, int(row["id"]), [*await self._memory_notes_of(conn, int(row["id"])), *notes])
        return int(row["id"])

    async def drop_memory_note(self, message_id: int, memory_id: int) -> None:
        """Take away the line about a memory, once the user has answered it."""
        async with self._tx() as conn:
            notes = await self._memory_notes_of(conn, message_id)
            await self._set_memory_notes(conn, message_id, [n for n in notes if n.memory_id != memory_id])

    async def trim_repairs(self, scope: str, keep: int) -> list[dict[str, Any]]:
        """Keep the `keep` repairs of a project that were made or used last. Nothing the user wrote or pinned goes.

        Returns those that went.
        """
        async with self._tx() as conn:
            async with conn.execute(
                "SELECT * FROM memories WHERE scope = ? AND author = 'model' AND pinned = 0"
                " ORDER BY MAX(updated_at, last_used) DESC, id DESC LIMIT -1 OFFSET ?",
                (scope, keep),
            ) as cur:
                gone = [dict(r) for r in await cur.fetchall()]
            for mem_id in (r["id"] for r in gone):
                await conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (mem_id,))
                await conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        return gone

    async def delete_memory(self, memory_id: int) -> bool:
        """Delete one memory row by ID."""
        async with self._tx() as conn:
            await conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
            cur = await conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return (cur.rowcount or 0) > 0

    async def delete_stale_memories(self) -> int:
        """Delete the memories marked stale, only when the user asks for it."""
        async with self._tx() as conn:
            async with conn.execute("SELECT id FROM memories WHERE stale = 1") as cur:
                ids = [int(r["id"]) for r in await cur.fetchall()]
            for mem_id in ids:
                await conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (mem_id,))
                await conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        return len(ids)

    async def delete_memories_matching(self, query: str) -> int:
        """Delete all memories containing `query` (used by `/forget`)."""
        needle = query.strip().lower()
        if not needle:
            return 0
        async with self._tx() as conn:
            async with conn.execute(
                "SELECT id FROM memories WHERE LOWER(content) LIKE ?", (f"%{needle}%",)
            ) as cur:
                ids = [int(r["id"]) for r in await cur.fetchall()]
            for mem_id in ids:
                await conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (mem_id,))
                await conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        return len(ids)

    async def clear_memories(self) -> int:
        """Remove all stored memories."""
        async with self._tx() as conn:
            cur = await conn.execute("DELETE FROM memories")
            await conn.execute("DELETE FROM memories_fts")
            return int(cur.rowcount or 0)

    # ---------------------------------------------------------------- chat spaces

    async def create_space(
        self, *, name: str, description: str = "", instructions: str = "", space_id: str | None = None
    ) -> dict[str, object]:
        now = utc_now_iso()
        sid = space_id or f"sp_{uuid.uuid4().hex[:10]}"
        async with self._tx() as conn:
            await conn.execute(
                """
                INSERT INTO chat_spaces (id, name, description, instructions, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sid, name.strip(), description.strip(), instructions.strip(), now, now),
            )
            async with conn.execute("SELECT * FROM chat_spaces WHERE id = ?", (sid,)) as cur:
                row = await cur.fetchone()
        return dict(row) if row is not None else {"id": sid, "name": name}

    async def list_spaces(self) -> list[dict[str, object]]:
        conn = self._require_conn()
        async with conn.execute(
            """
            SELECT s.*, COUNT(d.id) AS doc_count
            FROM chat_spaces s
            LEFT JOIN space_documents d ON d.space_id = s.id
            GROUP BY s.id
            ORDER BY s.updated_at DESC
            """
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def get_space(self, space_id: str) -> dict[str, object] | None:
        async with self._require_conn().execute(
            "SELECT * FROM chat_spaces WHERE id = ?", (space_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    async def update_space(
        self,
        space_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        instructions: str | None = None,
    ) -> dict[str, object] | None:
        existing = await self.get_space(space_id)
        if existing is None:
            return None
        new_name = name.strip() if name is not None else str(existing["name"])
        new_desc = description.strip() if description is not None else str(existing["description"])
        new_inst = instructions.strip() if instructions is not None else str(existing["instructions"])
        now = utc_now_iso()
        async with self._tx() as conn:
            await conn.execute(
                "UPDATE chat_spaces SET name = ?, description = ?, instructions = ?, updated_at = ? WHERE id = ?",
                (new_name, new_desc, new_inst, now, space_id),
            )
            async with conn.execute("SELECT * FROM chat_spaces WHERE id = ?", (space_id,)) as cur:
                row = await cur.fetchone()
        return dict(row) if row is not None else None

    async def delete_space(self, space_id: str) -> bool:
        async with self._tx() as conn:
            await conn.execute("DELETE FROM doc_fts WHERE session_id = ?", (f"space:{space_id}",))
            await conn.execute("UPDATE sessions SET space_id = '' WHERE space_id = ?", (space_id,))
            cur = await conn.execute("DELETE FROM chat_spaces WHERE id = ?", (space_id,))
            return (cur.rowcount or 0) > 0

    async def add_space_document(
        self,
        *,
        space_id: str,
        doc_id: str,
        filename: str,
        kind: str,
        mime: str,
        size: int,
        path: str,
        pages: int = 0,
        tokens: int = 0,
        ocr: str = "",
    ) -> dict[str, object]:
        now = utc_now_iso()
        async with self._tx() as conn:
            await conn.execute(
                """
                INSERT INTO space_documents (id, space_id, filename, kind, mime, size, path, pages, tokens, ocr, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (doc_id, space_id, filename, kind, mime, size, path, pages, tokens, ocr, now),
            )
            await conn.execute("UPDATE chat_spaces SET updated_at = ? WHERE id = ?", (now, space_id))
            async with conn.execute("SELECT * FROM space_documents WHERE id = ?", (doc_id,)) as cur:
                row = await cur.fetchone()
        return dict(row) if row is not None else {"id": doc_id, "space_id": space_id, "filename": filename}

    async def list_space_documents(self, space_id: str) -> list[dict[str, object]]:
        async with self._require_conn().execute(
            "SELECT * FROM space_documents WHERE space_id = ? ORDER BY created_at DESC",
            (space_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def delete_space_document(self, space_id: str, doc_id: str) -> dict[str, object] | None:
        async with self._tx() as conn:
            async with conn.execute(
                "SELECT * FROM space_documents WHERE space_id = ? AND id = ?", (space_id, doc_id)
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None
            await conn.execute(
                "DELETE FROM doc_fts WHERE session_id = ? AND doc_id = ?", (f"space:{space_id}", doc_id)
            )
            await conn.execute("DELETE FROM space_documents WHERE id = ?", (doc_id,))
        return dict(row)
