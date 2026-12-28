"""Capability permission broker with SQLite persistent rules and approval callbacks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import suppress
from enum import StrEnum
import os
from pathlib import Path
from urllib.parse import quote

import aiosqlite
from pydantic import BaseModel, Field

from harnass.config import TerminalMode
from harnass.models import utc_now_iso
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.permissions.protected import is_guarded_folder, is_sensitive_path, is_within_workspace


class ActionKind(StrEnum):
    """Capability categories gated by PermissionManager."""

    FS_READ = "fs_read"
    FS_EDIT = "fs_edit"
    CMD_EXEC = "cmd_exec"
    NETWORK = "network"
    MCP_TOOL = "mcp_tool"


class ApprovalScope(StrEnum):
    """User authorization persistence scopes."""

    ONCE = "once"
    SESSION = "session"
    ALWAYS = "always"
    DENY = "deny"


class PermissionPromptRequest(BaseModel):
    """Structured prompt surfaced to CLI or Phase 5 UI when user approval is needed."""

    session_id: str
    action: ActionKind
    target: str
    summary: str
    diff_preview: str | None = None
    # What a tool of another program gets, by name and as readable text
    arguments: dict[str, str] = Field(default_factory=dict)
    risk_level: str = "normal"


class PermissionDecision(BaseModel):
    """Outcome of a permission check."""

    allowed: bool
    scope: ApprovalScope = ApprovalScope.ONCE
    reason: str = ""
    user_note: str | None = None


class StoredPermissionRule(BaseModel):
    """Persisted `always` permission rule stored in SQLite."""

    id: int
    workspace_root: str
    action: ActionKind
    pattern: str
    created_at: str = Field(default_factory=utc_now_iso)


ApprovalCallback = Callable[
    [PermissionPromptRequest], Awaitable[PermissionDecision]
]

_PERM_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS permission_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_root TEXT NOT NULL,
    action TEXT NOT NULL,
    pattern TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(workspace_root, action, pattern)
);
CREATE TABLE IF NOT EXISTS session_grants (
    session_id TEXT NOT NULL,
    action TEXT NOT NULL,
    pattern TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, action, pattern)
);
"""


class PermissionManager:
    """Enforces file/folder, network, and 3-mode terminal permissions."""

    def __init__(
        self,
        db_path: Path,
        *,
        approval_callback: ApprovalCallback | None = None,
        auto_allow_workspace_reads: bool = True,
        auto_allow_workspace_edits: bool = False,
    ) -> None:
        self.db_path = db_path
        self.approval_callback = approval_callback
        self.auto_allow_workspace_reads = auto_allow_workspace_reads
        self.auto_allow_workspace_edits = auto_allow_workspace_edits
        self._conn: aiosqlite.Connection | None = None
        # session_id -> {(action, pattern)}
        self._session_grants: dict[str, set[tuple[ActionKind, str]]] = {}

    async def initialize(self) -> None:
        """Open SQLite permissions store and create schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        with suppress(OSError):
            os.chmod(self.db_path, 0o600)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(_PERM_SCHEMA)
        await self._conn.commit()
        async with self._conn.execute("SELECT session_id, action, pattern FROM session_grants") as cur:
            for row in await cur.fetchall():
                with suppress(ValueError):
                    self._session_grants.setdefault(row["session_id"], set()).add(
                        (ActionKind(row["action"]), row["pattern"])
                    )

    async def close(self) -> None:
        """Close SQLite permissions store."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("PermissionManager not initialized.")
        return self._conn

    def _matches_rule(self, pattern: str, candidate: str) -> bool:
        if pattern == "*":
            return True
        if pattern.endswith("*"):
            return candidate.startswith(pattern[:-1])
        return candidate == pattern

    async def _is_granted(
        self, session_id: str, workspace_root: Path, action: ActionKind, target: str
    ) -> bool:
        # 1. Session grants
        for act, pat in self._session_grants.get(session_id, set()):
            if act == action and self._matches_rule(pat, target):
                return True

        # 2. Persistent DB rules
        conn = self._require_conn()
        ws = str(workspace_root.resolve())
        async with conn.execute(
            "SELECT pattern FROM permission_rules WHERE workspace_root IN (?, '*') AND action = ?",
            (ws, action.value),
        ) as cur:
            rows = await cur.fetchall()
        return any(self._matches_rule(r["pattern"], target) for r in rows)

    async def grant_rule(
        self,
        session_id: str,
        workspace_root: Path,
        action: ActionKind,
        pattern: str,
        scope: ApprovalScope,
    ) -> None:
        """Record a session or persistent `always` permission rule."""
        if scope == ApprovalScope.SESSION:
            self._session_grants.setdefault(session_id, set()).add((action, pattern))
            conn = self._require_conn()
            await conn.execute(
                """
                INSERT OR IGNORE INTO session_grants (session_id, action, pattern, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, action.value, pattern, utc_now_iso()),
            )
            await conn.commit()
            return
        if scope == ApprovalScope.ALWAYS:
            conn = self._require_conn()
            await conn.execute(
                """
                INSERT OR IGNORE INTO permission_rules (workspace_root, action, pattern, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (str(workspace_root.resolve()), action.value, pattern, utc_now_iso()),
            )
            await conn.commit()

    async def list_rules(self) -> list[StoredPermissionRule]:
        """List all persisted `always` rules."""
        conn = self._require_conn()
        async with conn.execute(
            "SELECT * FROM permission_rules ORDER BY id ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [
            StoredPermissionRule(
                id=r["id"],
                workspace_root=r["workspace_root"],
                action=ActionKind(r["action"]),
                pattern=r["pattern"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    async def revoke_rule(self, rule_id: int) -> None:
        """Delete a persisted permission rule by ID."""
        conn = self._require_conn()
        await conn.execute("DELETE FROM permission_rules WHERE id = ?", (rule_id,))
        await conn.commit()

    async def forget_tools(self, server: str) -> None:
        """Take back what was allowed for the tools of a server that was removed or replaced."""
        allowed = [(rule.id, rule.pattern) for rule in await self.list_rules() if rule.action == ActionKind.MCP_TOOL]
        for rule_id, pattern in allowed:
            if pattern.startswith(f"{server}/"):
                await self.revoke_rule(rule_id)
        for grants in self._session_grants.values():
            grants -= {g for g in grants if g[0] == ActionKind.MCP_TOOL and g[1].startswith(f"{server}/")}
        conn = self._require_conn()
        await conn.execute(
            "DELETE FROM session_grants WHERE action = ? AND pattern LIKE ?",
            (ActionKind.MCP_TOOL.value, f"{server}/%"),
        )
        await conn.commit()

    async def _request_approval(
        self,
        req: PermissionPromptRequest,
        workspace_root: Path,
        persist_pattern: str,
    ) -> PermissionDecision:
        if self.approval_callback is None:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason=f"Permission denied (no interactive approval handler): {req.summary}",
            )
        decision = await self.approval_callback(req)
        once_only = req.risk_level in ("elevated", "unwalled") or (
            req.risk_level == "sensitive" and req.action == ActionKind.FS_EDIT
        )
        if (
            decision.allowed
            and not once_only
            and decision.scope in (ApprovalScope.SESSION, ApprovalScope.ALWAYS)
        ):
            await self.grant_rule(
                req.session_id,
                workspace_root,
                req.action,
                persist_pattern,
                decision.scope,
            )
        return decision

    async def _preapproved_read(
        self, session_id: str, workspace_root: Path, resolved: Path
    ) -> PermissionDecision | None:
        """Return an allow decision when reading `resolved` needs no prompt, else None."""
        if (
            self.auto_allow_workspace_reads
            and not is_sensitive_path(resolved)
            and is_within_workspace(resolved, workspace_root)
        ):
            return PermissionDecision(allowed=True, reason="Workspace read auto-allowed.")
        if await self._is_granted(
            session_id, workspace_root, ActionKind.FS_READ, str(resolved)
        ):
            return PermissionDecision(allowed=True, reason="Matched saved read rule.")
        return None

    async def can_read_without_prompt(
        self, session_id: str, workspace_root: Path, target_path: Path
    ) -> bool:
        """True when `authorize_read` would allow this path without asking the user.

        Tools other than `fs_read` check this before quoting file content in a message.
        """
        resolved = target_path.expanduser().resolve()
        return await self._preapproved_read(session_id, workspace_root, resolved) is not None

    async def authorize_read(
        self, session_id: str, workspace_root: Path, target_path: Path
    ) -> PermissionDecision:
        """Authorize file/folder read; always prompt on sensitive or outside-workspace paths."""
        resolved = target_path.expanduser().resolve()
        preapproved = await self._preapproved_read(session_id, workspace_root, resolved)
        if preapproved is not None:
            return preapproved

        sensitive = is_sensitive_path(resolved)
        risk = "sensitive" if sensitive else "outside_workspace"
        summary = (
            f"Sensitive file read: {resolved}"
            if sensitive
            else f"Read outside workspace: {resolved}"
        )
        return await self._request_approval(
            PermissionPromptRequest(
                session_id=session_id,
                action=ActionKind.FS_READ,
                target=str(resolved),
                summary=summary,
                risk_level=risk,
            ),
            workspace_root,
            str(resolved),
        )

    async def authorize_edit(
        self,
        session_id: str,
        workspace_root: Path,
        target_path: Path,
        diff_preview: str,
        terminal_mode: TerminalMode = TerminalMode.ADVANCED,
    ) -> PermissionDecision:
        """Authorize file edit/create with unified diff preview.

        Protected files, files outside the project and folders such as `.git` are always asked
        about, whatever the mode.
        """
        if terminal_mode == TerminalMode.BASIC:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason=(
                    "The user only allows reading and testing in this session. Describe the change "
                    "instead. The user can allow edits next to the message box."
                ),
            )
        resolved = target_path.expanduser().resolve()
        sensitive = is_sensitive_path(resolved)
        inside_ws = is_within_workspace(resolved, workspace_root)
        accepts = terminal_mode in (TerminalMode.ACCEPT_EDITS, TerminalMode.BYPASS)
        if not sensitive and inside_ws and (
            self.auto_allow_workspace_edits
            or (accepts and not is_guarded_folder(resolved, workspace_root))
        ):
            return PermissionDecision(allowed=True, reason="Edits in this project are accepted.")

        # Sensitive files NEVER auto-match wildcard rules
        rule_target = str(resolved)
        if not sensitive and await self._is_granted(
            session_id, workspace_root, ActionKind.FS_EDIT, rule_target
        ):
            return PermissionDecision(allowed=True, reason="Matched saved edit rule.")

        risk = "sensitive" if sensitive else ("normal" if inside_ws else "outside_workspace")
        return await self._request_approval(
            PermissionPromptRequest(
                session_id=session_id,
                action=ActionKind.FS_EDIT,
                target=str(resolved),
                summary=f"Apply edit to {resolved}",
                diff_preview=diff_preview,
                risk_level=risk,
            ),
            workspace_root,
            rule_target,
        )

    async def authorize_command(
        self,
        session_id: str,
        workspace_root: Path,
        cwd: Path,
        command: str,
        terminal_mode: TerminalMode,
        *,
        typed_by_user: bool = False,
        allow_elevated: bool = False,
        relax_cwd: bool = False,
    ) -> PermissionDecision:
        """Authorize a command under the rules of the chosen mode.

        A command the user typed needs no second confirmation, but the mode's blocks still apply.
        """
        pol = TerminalPolicyEngine.evaluate(
            command,
            cwd,
            workspace_root,
            terminal_mode,
            allow_elevated=allow_elevated,
            relax_cwd=relax_cwd,
        )
        if not pol.allowed:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason=pol.reason,
            )
        if typed_by_user or not pol.requires_approval:
            return PermissionDecision(allowed=True, reason=pol.reason)

        stripped = command.strip()
        if pol.risk == "elevated":
            return await self._request_approval(
                PermissionPromptRequest(
                    session_id=session_id,
                    action=ActionKind.CMD_EXEC,
                    target=stripped,
                    summary=f"Run privileged package command: {stripped} ({pol.reason})",
                    risk_level="elevated",
                ),
                workspace_root,
                stripped,
            )
        # Prevent a literal trailing `*` in a shell command from becoming a prefix wildcard rule
        safe_cmd = f"{stripped[:-1]}%2A" if stripped.endswith("*") else stripped
        resolved_cwd = cwd.expanduser().resolve()
        resolved_ws = workspace_root.expanduser().resolve()
        rule_target = safe_cmd if resolved_cwd == resolved_ws else f"cwd={resolved_cwd}::{safe_cmd}"

        if await self._is_granted(
            session_id, workspace_root, ActionKind.CMD_EXEC, rule_target
        ):
            return PermissionDecision(allowed=True, reason="Matched saved command rule.")

        return await self._request_approval(
            PermissionPromptRequest(
                session_id=session_id,
                action=ActionKind.CMD_EXEC,
                target=stripped,
                summary=f"Run in `{cwd}` ({terminal_mode.value}): {stripped}"
                + (f" ({pol.reason})" if pol.risk == "sensitive" else ""),
                risk_level=pol.risk,
            ),
            workspace_root,
            rule_target,
        )

    async def authorize_analysis(
        self, session_id: str, workspace_root: Path, code: str, terminal_mode: TerminalMode
    ) -> PermissionDecision:
        """Ask before Python runs that this computer cannot wall in. It is asked about every time."""
        if terminal_mode == TerminalMode.BASIC:
            return PermissionDecision(
                allowed=False, scope=ApprovalScope.DENY, reason="The user only allows reading and testing here."
            )
        if terminal_mode == TerminalMode.BYPASS:
            return PermissionDecision(allowed=True, reason="Full access.")
        return await self._request_approval(
            PermissionPromptRequest(
                session_id=session_id,
                action=ActionKind.CMD_EXEC,
                target=code.strip(),
                summary="Run Python on the attached data files",
                risk_level="unwalled",
            ),
            workspace_root,
            "",
        )

    async def authorize_network(
        self,
        session_id: str,
        workspace_root: Path,
        target: str,
        *,
        web_enabled: bool,
    ) -> PermissionDecision:
        """Enforce explicit user `[Web: ON]` toggle for `web` search & fetch calls."""
        if not web_enabled:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="Web search is currently OFF. Ask user to enable `[Web: ON]` or run `/web`.",
            )
        return PermissionDecision(allowed=True, reason="Session web search toggle is ON.")

    async def authorize_tool(
        self,
        session_id: str,
        workspace_root: Path,
        server: str,
        tool: str,
        arguments: dict[str, str],
        terminal_mode: TerminalMode,
    ) -> PermissionDecision:
        """Authorize a call of a tool that belongs to another program.

        Nobody can check what it does, and what its server says about it proves nothing. So it
        always asks, except with full access or when the user allowed this tool by name.
        """
        if terminal_mode == TerminalMode.BASIC:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason=(
                    "The user only allows reading and testing in this session, and extra tools can do more. "
                    "Continue without them."
                ),
            )
        if terminal_mode == TerminalMode.BYPASS:
            return PermissionDecision(allowed=True, reason="Full access.")

        # A `*` at the end of a rule means "everything that starts like this", so a tool must not bring one
        name = quote(tool, safe=" ")
        target = f"{server}/{name}"
        if await self._is_granted(session_id, workspace_root, ActionKind.MCP_TOOL, target):
            return PermissionDecision(allowed=True, reason="Matched saved tool rule.")
        return await self._request_approval(
            PermissionPromptRequest(
                session_id=session_id,
                action=ActionKind.MCP_TOOL,
                target=target,
                summary=f"Use `{name}` from `{server}`",
                arguments=arguments,
            ),
            workspace_root,
            target,
        )
