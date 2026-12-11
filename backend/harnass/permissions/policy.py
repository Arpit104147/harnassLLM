"""Sensitive path classification and 3-mode deterministic terminal isolation."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harnass.config import TerminalMode


_SENSITIVE_FILENAMES = frozenset(
    {
        ".env",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "shadow",
        "sudoers",
        "authorized_keys",
        "credentials",
    }
)
_SENSITIVE_DIR_MARKERS = (".ssh", ".gnupg", ".aws", ".kube")
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")

_SUBSHELL_RE = re.compile(r"(`|\$\()")

_HARMFUL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:^|\s)rm\s+[^\n]*--no-preserve-root"),
        "Blocked catastrophic `rm --no-preserve-root`.",
    ),
    (
        re.compile(
            r"(?:^|\s)(?:sudo\s+)?rm\s+-[a-zA-Z]*[rR][a-zA-Z]*[fF]?[a-zA-Z]*\s+(?:/\s*$|/\*|/(?:etc|usr|var|bin|sbin|lib|boot|dev|proc|sys|home)\b(?:/|\s|$)|~(?:/|\s|$)|\$HOME(?:/|\s|$)|\"/\")"
        ),
        "Blocked destructive recursive `rm` on system or home directory.",
    ),
    (
        re.compile(
            r"(?:^|\s)(?:sudo\s+)?rm\s+-[a-zA-Z]*[fF][a-zA-Z]*[rR][a-zA-Z]*\s+(?:/\s*$|/\*|/(?:etc|usr|var|bin|sbin|lib|boot|dev|proc|sys|home)\b(?:/|\s|$)|~(?:/|\s|$)|\$HOME(?:/|\s|$))"
        ),
        "Blocked destructive recursive `rm` on system or home directory.",
    ),
    (
        re.compile(r"(?:^|\s)(?:sudo\s+)?(?:mkfs(?:\.[a-z0-9]+)?|wipefs|shred\s+/dev/)"),
        "Blocked raw disk/filesystem wipe utility.",
    ),
    (
        re.compile(r"(?:^|\s)(?:sudo\s+)?dd\b[^\n]*\bof=/dev/"),
        "Blocked raw block-device `dd` write.",
    ),
    (
        re.compile(r"(?:^|\s)(?:fdisk|parted|gdisk|cfdisk)\s+/dev/"),
        "Blocked raw disk partition modification.",
    ),
    (
        re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        "Blocked fork bomb pattern.",
    ),
    (
        re.compile(r">\s*/(?:boot|sys/firmware|proc/sysrq-trigger)\b"),
        "Blocked destructive kernel/boot write.",
    ),
    (
        re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|dash)\b"),
        "Blocked blind remote pipe-to-shell execution (`curl|sh` / `wget|bash`).",
    ),
    (
        re.compile(r"\bchmod\s+-R\s+777\s+/\s*$"),
        "Blocked recursive root permission wipe.",
    ),
)

_ADVANCED_BLOCKED_CMDS = frozenset(
    {
        "sudo",
        "su",
        "pkexec",
        "doas",
        "systemctl",
        "service",
        "mount",
        "umount",
        "iptables",
        "ip6tables",
        "nft",
        "ufw",
        "useradd",
        "usermod",
        "userdel",
        "groupadd",
        "passwd",
        "chown",
        "shutdown",
        "reboot",
        "poweroff",
        "halt",
        "mkfs",
        "dd",
        "fdisk",
        "parted",
        "wipefs",
        "ssh",
        "scp",
        "sftp",
        "nc",
        "netcat",
        "ncat",
        "socat",
        "telnet",
        "printenv",
    }
)

_BASIC_SAFE_HEADS = frozenset(
    {
        "ls",
        "pwd",
        "head",
        "tail",
        "wc",
        "rg",
        "grep",
        "cat",
        "stat",
        "file",
        "which",
        "echo",
        "pytest",
        "tsc",
        "find",
    }
)
_BASIC_GIT_SUBCMDS = frozenset({"status", "diff", "log", "show"})
_BASIC_FIND_FORBIDDEN = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint"})


@dataclass(frozen=True)
class CommandDecision:
    """Result of evaluating a shell command against TerminalMode policy."""

    allowed: bool
    requires_approval: bool
    risk: Literal["safe", "mutating", "sensitive", "harmful"]
    reason: str


def is_within_workspace(path: Path, workspace_root: Path) -> bool:
    """Return True if resolved `path` is inside or equal to `workspace_root`."""
    try:
        resolved_ws = workspace_root.expanduser().resolve()
        resolved_target = path.expanduser().resolve()
        return resolved_target == resolved_ws or resolved_ws in resolved_target.parents
    except OSError:
        return False


def is_sensitive_path(path: Path) -> bool:
    """Return True if `path` points to credentials, keys, `.env*`, or system secrets."""
    raw = str(path)
    expanded = str(path.expanduser())
    name = path.name.lower()

    if name in _SENSITIVE_FILENAMES or name.startswith(".env."):
        return True
    if name.endswith(_SENSITIVE_SUFFIXES):
        return True
    if "credentials" in name and name.endswith((".json", ".yaml", ".yml", ".toml")):
        return True

    parts_lower = {p.lower() for p in Path(expanded).parts}
    if any(marker in parts_lower for marker in _SENSITIVE_DIR_MARKERS):
        return True

    for sys_secret in ("/etc/shadow", "/etc/gshadow", "/etc/sudoers"):
        if expanded == sys_secret or raw == sys_secret or expanded.startswith("/etc/sudoers.d/"):
            return True
    return False


_DOTENV_TOKEN_RE = re.compile(
    r"(?:^|[/'\"=\s,(])\.env(?:\.[A-Za-z0-9_\-]+)?(?=$|[\s'\",;)])",
    re.IGNORECASE,
)


def _extract_path_candidates(tok: str) -> list[str]:
    """Return raw token plus embedded path values from `flag=path` or `-fpath` arguments."""
    candidates = [tok]
    if "=" in tok:
        val = tok.split("=", 1)[1]
        if val:
            candidates.append(val)
    if len(tok) > 2 and tok.startswith("-") and not tok.startswith("--"):
        tail = tok[2:]
        if tail.startswith(("/", "~")) or ".." in Path(tail).parts:
            candidates.append(tail)
    return candidates


def _token_looks_sensitive(tok: str) -> bool:
    """Check if a command argument token (or embedded `flag=path`) references a sensitive path."""
    for cand in _extract_path_candidates(tok):
        lower = cand.lower()
        if any(
            marker in lower
            for marker in (
                "/.ssh",
                "~/.ssh",
                "/.gnupg",
                "~/.gnupg",
                "/.aws",
                "~/.aws",
                "/etc/shadow",
                "/etc/sudoers",
                "id_rsa",
                "id_ed25519",
            )
        ):
            return True
        if _DOTENV_TOKEN_RE.search(cand):
            return True
        if not cand.startswith("-") and is_sensitive_path(Path(cand)):
            return True
    return False


def _is_basic_safe_command(
    tokens: list[str], cwd: Path, workspace_root: Path
) -> tuple[bool, str]:
    """Validate whether parsed `tokens` match strict Basic read/test allowlist."""
    if not tokens:
        return False, "Empty command."
    head = Path(tokens[0]).name

    # Check all arguments (including `flag=path` / `-fpath`) stay inside workspace and aren't sensitive
    for tok in tokens[1:]:
        if _token_looks_sensitive(tok):
            return False, f"Sensitive path reference `{tok}` is blocked."
        for cand in _extract_path_candidates(tok):
            if cand.startswith("/") or cand.startswith("~") or ".." in Path(cand).parts:
                candidate = Path(cand).expanduser()
                if not candidate.is_absolute():
                    candidate = cwd / candidate
                if not is_within_workspace(candidate, workspace_root):
                    return False, f"Path `{tok}` escapes workspace `{workspace_root}`."

    if head in _BASIC_SAFE_HEADS:
        if head == "find" and any(t in _BASIC_FIND_FORBIDDEN for t in tokens[1:]):
            return False, "`find` execution/deletion flags are blocked in Basic mode."
        return True, "Allowed by Basic read/test allowlist."

    if head == "git":
        if len(tokens) >= 2 and tokens[1] in _BASIC_GIT_SUBCMDS:
            return True, "Read-only git inspection allowed."
        return False, "Only `git status|diff|log|show` are allowed in Basic mode."

    if head in ("python", "python3") and tokens[1:3] == ["-m", "pytest"]:
        return True, "Safe pytest invocation allowed."
    if head == "node" and tokens[1:2] == ["--check"]:
        return True, "Safe JS syntax check allowed."
    if head == "uv" and tokens[1:3] == ["run", "pytest"]:
        return True, "Safe pytest invocation allowed."
    if head == "cargo" and tokens[1:2] in (["check"], ["test"]):
        return True, "Safe cargo check/test allowed."
    if head == "ruff" and tokens[1:2] == ["check"]:
        return True, "Safe ruff lint check allowed."
    if head == "npx" and tokens[1:3] == ["tsc", "--noEmit"]:
        return True, "Safe TypeScript check allowed."

    return False, f"`{head}` is outside Basic allowlist."


_INLINE_SCRIPT_BLOCKED_CMDS = frozenset(
    {
        "sudo",
        "su",
        "pkexec",
        "doas",
        "printenv",
        "mkfs",
        "wipefs",
        "fdisk",
        "parted",
        "systemctl",
        "iptables",
        "ip6tables",
        "useradd",
        "usermod",
        "userdel",
        "passwd",
    }
)


def _lex_subcommands(command: str) -> tuple[list[list[str]], bool]:
    """Lex command cleanly while detecting unquoted chaining/pipes/redirections/newlines."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|><\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    split_chars = set(";&|\n")
    redir_chars = set("><")
    has_unquoted_meta = bool(_SUBSHELL_RE.search(command))
    parsed: list[list[str]] = []
    cur: list[str] = []
    for tok in lex:
        if tok and set(tok) <= split_chars:
            has_unquoted_meta = True
            if cur:
                parsed.append(cur)
                cur = []
        elif tok and set(tok) <= redir_chars:
            has_unquoted_meta = True
        else:
            cur.append(tok)
    if cur:
        parsed.append(cur)
    return parsed, has_unquoted_meta


def _extract_subcommands(command: str) -> list[list[str]]:
    """Lex chained/piped command segments into argv lists for Advanced checking."""
    parsed, _ = _lex_subcommands(command)
    return parsed


def _unwrap_effective_tokens(tokens: list[str]) -> list[str]:
    """Peel transparent execution wrappers (`env`, `command`, `timeout`, `xargs`, ...) cleanly."""
    cur = list(tokens)
    while cur:
        head = Path(cur[0]).name
        rest = cur[1:]
        if head in ("exec", "nohup", "time", "builtin", "setsid"):
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
            if not rest:
                return cur
            cur = rest
            continue
        if head == "command":
            if any(t in ("-v", "-V") for t in rest):
                return cur
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
            if not rest:
                return cur
            cur = rest
            continue
        if head == "env":
            idx = 0
            while idx < len(rest):
                t = rest[idx]
                if t in ("-u", "-C", "--unset", "--chdir"):
                    idx += 2
                    continue
                if t.startswith("-") or ("=" in t and not t.startswith("/")):
                    idx += 1
                    continue
                break
            if idx >= len(rest):
                return ["env"]
            cur = rest[idx:]
            continue
        if head in ("nice", "stdbuf"):
            idx = 0
            while idx < len(rest):
                t = rest[idx]
                if t in ("-n", "-i", "-o", "-e", "--adjustment"):
                    idx += 2
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            if idx >= len(rest):
                return cur
            cur = rest[idx:]
            continue
        if head == "timeout":
            idx = 0
            while idx < len(rest):
                t = rest[idx]
                if t in ("-s", "-k", "--signal", "--kill-after"):
                    idx += 2
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                idx += 1  # skip duration operand
                break
            if idx >= len(rest):
                return cur
            cur = rest[idx:]
            continue
        if head == "xargs":
            idx = 0
            while idx < len(rest):
                t = rest[idx]
                if t in ("-n", "-P", "-I", "-d", "-L", "-s", "-a", "-E"):
                    idx += 2
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            if idx >= len(rest):
                return cur
            cur = rest[idx:]
            continue
        break
    return cur


class TerminalPolicyEngine:
    """Deterministic validator enforcing Basic / Advanced / Bypass command isolation."""

    @staticmethod
    def evaluate(
        command: str,
        cwd: Path,
        workspace_root: Path,
        mode: TerminalMode,
    ) -> CommandDecision:
        """Classify a shell command under the active TerminalMode."""
        cmd = command.strip()
        if not cmd:
            return CommandDecision(
                allowed=False,
                requires_approval=False,
                risk="sensitive",
                reason="Empty command rejected.",
            )

        # 1. Non-bypassable catastrophic harmful guardrail (ALL modes, including BYPASS)
        for pattern, msg in _HARMFUL_PATTERNS:
            if pattern.search(cmd):
                return CommandDecision(
                    allowed=False,
                    requires_approval=False,
                    risk="harmful",
                    reason=msg,
                )

        # 2. BYPASS mode allows everything not caught by catastrophic guardrail
        if mode == TerminalMode.BYPASS:
            return CommandDecision(
                allowed=True,
                requires_approval=False,
                risk="mutating",
                reason="Bypass mode active (passed harmful command guardrail).",
            )

        # Basic and Advanced both enforce workspace-scoped CWD
        if not is_within_workspace(cwd, workspace_root):
            return CommandDecision(
                allowed=False,
                requires_approval=False,
                risk="sensitive",
                reason=f"[{mode.value}] Working directory `{cwd}` is outside workspace `{workspace_root}`.",
            )

        # 3. BASIC mode: strict safe allowlist with zero shell chaining/pipes
        if mode == TerminalMode.BASIC:
            try:
                basic_subcmds, has_meta = _lex_subcommands(cmd)
            except ValueError as exc:
                return CommandDecision(
                    allowed=False,
                    requires_approval=False,
                    risk="sensitive",
                    reason=f"[Basic mode] Unparseable command syntax: {exc}",
                )
            if has_meta or len(basic_subcmds) != 1:
                return CommandDecision(
                    allowed=False,
                    requires_approval=False,
                    risk="sensitive",
                    reason="[Basic mode] Shell chaining, pipes, redirections, and subshells are blocked.",
                )
            ok, reason = _is_basic_safe_command(basic_subcmds[0], cwd, workspace_root)
            return CommandDecision(
                allowed=ok,
                requires_approval=False,
                risk="safe" if ok else "sensitive",
                reason=reason if ok else f"[Basic mode] {reason}",
            )

        # 4. ADVANCED mode: block sensitive commands/paths & gate mutating workspace commands
        try:
            subcmds, has_meta = _lex_subcommands(cmd)
        except ValueError as exc:
            return CommandDecision(
                allowed=False,
                requires_approval=False,
                risk="sensitive",
                reason=f"[Advanced mode] Unparseable command syntax: {exc}",
            )

        for raw_toks in subcmds:
            eff_toks = _unwrap_effective_tokens(raw_toks)
            head = Path(eff_toks[0]).name
            if head in _ADVANCED_BLOCKED_CMDS:
                return CommandDecision(
                    allowed=False,
                    requires_approval=False,
                    risk="sensitive",
                    reason=f"[Advanced mode] Sensitive/privileged command `{head}` is blocked.",
                )
            if head == "env" and len(eff_toks) == 1:
                return CommandDecision(
                    allowed=False,
                    requires_approval=False,
                    risk="sensitive",
                    reason="[Advanced mode] Bare `env` secret dump is blocked.",
                )
            if head == "chmod" and any("+s" in t or "4755" in t for t in eff_toks[1:]):
                return CommandDecision(
                    allowed=False,
                    requires_approval=False,
                    risk="sensitive",
                    reason="[Advanced mode] Setuid `chmod` is blocked.",
                )
            is_shell = head in ("sh", "bash", "zsh", "dash")
            is_script = head == "node" or head.startswith(("python", "perl", "ruby", "php"))
            for tok in eff_toks[1:]:
                if _token_looks_sensitive(tok):
                    return CommandDecision(
                        allowed=False,
                        requires_approval=False,
                        risk="sensitive",
                        reason=f"[Advanced mode] Sensitive path `{tok}` cannot be accessed via terminal.",
                    )
                if is_shell and any(
                    re.search(rf"\b{re.escape(b)}\b", tok) for b in _ADVANCED_BLOCKED_CMDS
                ):
                    return CommandDecision(
                        allowed=False,
                        requires_approval=False,
                        risk="sensitive",
                        reason="[Advanced mode] Privileged/sensitive command inside shell `-c` is blocked.",
                    )
                if is_script and any(
                    re.search(rf"\b{re.escape(b)}\b", tok) for b in _INLINE_SCRIPT_BLOCKED_CMDS
                ):
                    return CommandDecision(
                        allowed=False,
                        requires_approval=False,
                        risk="sensitive",
                        reason="[Advanced mode] Privileged/sensitive command inside inline script is blocked.",
                    )
                for cand in _extract_path_candidates(tok):
                    if (cand.startswith("/") or cand.startswith("~")) and not is_within_workspace(
                        Path(cand), workspace_root
                    ):
                        # Allow common read-only binaries/dev null, block mutating system paths
                        if cand not in ("/dev/null",) and head in (
                            "rm",
                            "mv",
                            "cp",
                            "chmod",
                            "truncate",
                            "tee",
                        ):
                            return CommandDecision(
                                allowed=False,
                                requires_approval=False,
                                risk="sensitive",
                                reason=f"[Advanced mode] Mutating outside-workspace path `{tok}` is blocked.",
                            )

        if not has_meta and len(subcmds) == 1:
            is_safe, safe_reason = _is_basic_safe_command(
                subcmds[0], cwd, workspace_root
            )
            if is_safe:
                return CommandDecision(
                    allowed=True,
                    requires_approval=False,
                    risk="safe",
                    reason=safe_reason,
                )

        return CommandDecision(
            allowed=True,
            requires_approval=True,
            risk="mutating",
            reason="[Advanced mode] Workspace command requires user approval.",
        )
