"""Async SQLite persistence for sessions, messages, and step logs."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import aiosqlite

from harnass.config import ProviderType, ReasoningMode, TerminalMode
from harnass.models import ChatMessage, SessionInfo, StepRecord, ToolCall, utc_now_iso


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
    terminal_mode TEXT NOT NULL DEFAULT 'advanced',
    reasoning_mode TEXT NOT NULL DEFAULT 'fast',
    last_prompt_tokens INTEGER NOT NULL DEFAULT 0,
    last_prefix_hash TEXT NOT NULL DEFAULT '',
    last_prefix_len INTEGER NOT NULL DEFAULT 0,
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
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    tool_call_id TEXT,
    tool_name TEXT,
    model_id TEXT,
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

CREATE INDEX IF NOT EXISTS idx_messages_session_active
    ON messages(session_id, is_archived, id);
CREATE INDEX IF NOT EXISTS idx_steps_session
    ON steps(session_id, step_number);
"""


class SessionStore:
    """Manages async SQLite storage for sessions, active turns, and step history."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def initialize(self) -> None:
        """Open SQLite connection and initialize schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(_SCHEMA_SQL)
        await self._conn.commit()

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
        terminal_mode: TerminalMode = TerminalMode.ADVANCED,
        reasoning_mode: ReasoningMode = ReasoningMode.FAST,
        session_id: str | None = None,
    ) -> SessionInfo:
        """Create and persist a new session row."""
        conn = self._require_conn()
        now = utc_now_iso()
        sid = session_id or f"s_{uuid.uuid4().hex[:10]}"
        info = SessionInfo(
            id=sid,
            workspace_root=str(workspace_root.resolve()),
            title=title,
            provider=provider,
            active_model_id=active_model_id,
            web_enabled=web_enabled,
            terminal_mode=terminal_mode,
            reasoning_mode=reasoning_mode,
            created_at=now,
            updated_at=now,
        )
        await conn.execute(
            """
            INSERT INTO sessions (
                id, workspace_root, title, provider, active_model_id,
                web_enabled, terminal_mode, reasoning_mode,
                last_prompt_tokens, last_prefix_hash, last_prefix_len,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                info.id,
                info.workspace_root,
                info.title,
                info.provider.value,
                info.active_model_id,
                int(info.web_enabled),
                info.terminal_mode.value,
                info.reasoning_mode.value,
                0,
                "",
                0,
                info.created_at,
                info.updated_at,
            ),
        )
        await conn.commit()
        return info

    async def get_session(self, session_id: str) -> SessionInfo | None:
        """Fetch a session by ID."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_session(row) if row is not None else None

    async def list_sessions(self, workspace_root: Path | None = None) -> list[SessionInfo]:
        """List sessions ordered by most recently updated."""
        conn = self._require_conn()
        if workspace_root is not None:
            query = (
                "SELECT * FROM sessions WHERE workspace_root = ? "
                "ORDER BY updated_at DESC"
            )
            params: tuple[object, ...] = (str(workspace_root.resolve()),)
        else:
            query = "SELECT * FROM sessions ORDER BY updated_at DESC"
            params = ()
        async with conn.execute(query, params) as cur:
            rows = await cur.fetchall()
        return [self._row_to_session(r) for r in rows]

    async def update_session_settings(
        self,
        session_id: str,
        *,
        provider: ProviderType | None = None,
        active_model_id: str | None = None,
        web_enabled: bool | None = None,
        terminal_mode: TerminalMode | None = None,
        reasoning_mode: ReasoningMode | None = None,
        last_prompt_tokens: int | None = None,
        last_prefix_hash: str | None = None,
        last_prefix_len: int | None = None,
    ) -> SessionInfo:
        """Update mutable session settings or KV tracking state."""
        existing = await self.get_session(session_id)
        if existing is None:
            raise KeyError(f"Unknown session: {session_id}")

        updated = existing.model_copy(
            update={
                "provider": provider if provider is not None else existing.provider,
                "active_model_id": (
                    active_model_id
                    if active_model_id is not None
                    else existing.active_model_id
                ),
                "web_enabled": (
                    web_enabled if web_enabled is not None else existing.web_enabled
                ),
                "terminal_mode": (
                    terminal_mode
                    if terminal_mode is not None
                    else existing.terminal_mode
                ),
                "reasoning_mode": (
                    reasoning_mode
                    if reasoning_mode is not None
                    else existing.reasoning_mode
                ),
                "last_prompt_tokens": (
                    last_prompt_tokens
                    if last_prompt_tokens is not None
                    else existing.last_prompt_tokens
                ),
                "last_prefix_hash": (
                    last_prefix_hash
                    if last_prefix_hash is not None
                    else existing.last_prefix_hash
                ),
                "last_prefix_len": (
                    last_prefix_len
                    if last_prefix_len is not None
                    else existing.last_prefix_len
                ),
                "updated_at": utc_now_iso(),
            }
        )
        conn = self._require_conn()
        await conn.execute(
            """
            UPDATE sessions SET
                provider = ?,
                active_model_id = ?,
                web_enabled = ?,
                terminal_mode = ?,
                reasoning_mode = ?,
                last_prompt_tokens = ?,
                last_prefix_hash = ?,
                last_prefix_len = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                updated.provider.value,
                updated.active_model_id,
                int(updated.web_enabled),
                updated.terminal_mode.value,
                updated.reasoning_mode.value,
                updated.last_prompt_tokens,
                updated.last_prefix_hash,
                updated.last_prefix_len,
                updated.updated_at,
                session_id,
            ),
        )
        await conn.commit()
        return updated

    async def append_message(
        self, session_id: str, message: ChatMessage, turn_index: int
    ) -> None:
        """Persist a chat message inside the active session window."""
        conn = self._require_conn()
        tool_calls_json = json.dumps(
            [tc.model_dump() for tc in message.tool_calls], ensure_ascii=False
        )
        await conn.execute(
            """
            INSERT INTO messages (
                session_id, turn_index, role, content, thinking,
                tool_calls_json, tool_call_id, tool_name, model_id,
                is_archived, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                session_id,
                turn_index,
                message.role,
                message.content,
                message.thinking,
                tool_calls_json,
                message.tool_call_id,
                message.name,
                message.model_id,
                message.created_at,
            ),
        )
        await conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?",
            (utc_now_iso(), session_id),
        )
        await conn.commit()

    async def get_active_messages(self, session_id: str) -> list[ChatMessage]:
        """Load non-archived messages in chronological order."""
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

        messages: list[ChatMessage] = []
        for r in rows:
            raw_calls = json.loads(r["tool_calls_json"] or "[]")
            messages.append(
                ChatMessage(
                    role=r["role"],
                    content=r["content"],
                    thinking=r["thinking"],
                    tool_calls=[ToolCall.model_validate(tc) for tc in raw_calls],
                    tool_call_id=r["tool_call_id"],
                    name=r["tool_name"],
                    model_id=r["model_id"],
                    created_at=r["created_at"],
                )
            )
        return messages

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
        conn = self._require_conn()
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
        await conn.commit()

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
            provider=ProviderType(row["provider"]),
            active_model_id=row["active_model_id"],
            web_enabled=bool(row["web_enabled"]),
            terminal_mode=TerminalMode(row["terminal_mode"]),
            reasoning_mode=ReasoningMode(row["reasoning_mode"]),
            last_prompt_tokens=row["last_prompt_tokens"],
            last_prefix_hash=row["last_prefix_hash"],
            last_prefix_len=row["last_prefix_len"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
