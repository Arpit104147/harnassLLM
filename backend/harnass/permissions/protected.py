"""Which files hold keys, passwords and chats, and whether a place belongs to the project."""

from __future__ import annotations

import itertools
import os
import re
from pathlib import Path

_SENSITIVE_FILENAMES = frozenset(
    {
        ".envrc",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".my.cnf",
        ".htpasswd",
        ".dockercfg",
        ".vault-token",
        ".git-credentials",
        "id_rsa",
        "id_dsa",
        "id_ed25519",
        "id_ecdsa",
        "shadow",
        "sudoers",
        "authorized_keys",
        "credentials",
    }
)
_SENSITIVE_DIR_MARKERS = (".ssh", ".gnupg", ".aws", ".kube", ".azure", ".password-store")
_SENSITIVE_PATH_ENDINGS = (
    (".docker", "config.json"),
    (".config", "gcloud"),
    (".config", "gh"),
    # This app's own keys, chats, extra tools and saved permissions
    ("local-harness", "settings.json"),
    ("local-harness", "mcp.json"),
    ("local-harness", "permissions.db"),
    ("local-harness", "sessions.db"),
    ("local-harness", "read_chats"),
    ("runtime", "read_chats"),
)
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx")
_ENV_EXAMPLE_SUFFIXES = (".example", ".sample", ".template", ".dist")


def full_path(path: Path) -> Path:
    """Fill in `~` and links. Text such as `~5` names no user and stays as it is, like in bash."""
    return Path(os.path.realpath(os.path.expanduser(path)))


def is_guarded_folder(path: Path, workspace_root: Path) -> bool:
    """Return True for folders in a project whose files change what the computer or the model does.

    A file in `.git/hooks` runs with the next commit, and `.harness` holds rules and skills.
    """
    try:
        inside = full_path(path).relative_to(full_path(workspace_root))
    except (OSError, ValueError):
        return False
    return any(part in (".git", ".harness", ".venv", "venv", "node_modules") for part in inside.parts)


def is_within_workspace(path: Path, workspace_root: Path) -> bool:
    """Return True if resolved `path` is inside or equal to `workspace_root`."""
    try:
        resolved_ws = full_path(workspace_root)
        resolved_target = full_path(path)
        return resolved_target == resolved_ws or resolved_ws in resolved_target.parents
    except OSError:
        return False


def _is_env_file(name: str) -> bool:
    if name.endswith(_ENV_EXAMPLE_SUFFIXES):
        return False
    return name.startswith((".env.", ".env-", ".env_")) or name.endswith(".env")


def is_sensitive_path(path: Path) -> bool:
    """Return True if `path` points to credentials, keys, `.env*`, or system secrets."""
    raw = str(path)
    expanded = os.path.expanduser(raw)
    name = path.name.lower()

    if name in _SENSITIVE_FILENAMES or _is_env_file(name):
        return True
    if name.endswith(_SENSITIVE_SUFFIXES):
        return True
    if ("credentials" in name or name.startswith("secrets.")) and name.endswith(
        (".json", ".yaml", ".yml", ".toml")
    ):
        return True

    parts = [p.lower() for p in Path(expanded).parts]
    if any(marker in parts for marker in _SENSITIVE_DIR_MARKERS):
        return True
    if any(pair in _SENSITIVE_PATH_ENDINGS for pair in itertools.pairwise(parts)):
        return True

    for sys_secret in ("/etc/shadow", "/etc/gshadow", "/etc/sudoers"):
        if expanded == sys_secret or raw == sys_secret or expanded.startswith("/etc/sudoers.d/"):
            return True
    return False


# Also finds `.env` inside a script argument such as `open('.env')`, or in `HEAD:.env`
_DOTENV_TOKEN_RE = re.compile(
    r"(?:^|[/'\"=\s,(:])(\.env(?:[.\-_][A-Za-z0-9_\-.]+)?)(?=$|[\s'\",;):])",
    re.IGNORECASE,
)


def extract_path_candidates(tok: str) -> list[str]:
    """Return raw token plus embedded path values from `flag=path` or `-fpath` arguments."""
    candidates = [tok]
    if "=" in tok:
        val = tok.split("=", 1)[1]
        if val:
            candidates.append(val)
    if len(tok) > 2 and tok.startswith("-") and not tok.startswith("--"):
        tail = tok[2:]
        if (
            tail.startswith(("/", "~"))
            or ".." in Path(tail).parts
            or is_sensitive_path(Path(tail))
            or bool(_DOTENV_TOKEN_RE.search(tail))
        ):
            candidates.append(tail)
    if ":" in tok and not tok.startswith(("http://", "https://", ":(exclude)")):
        after_colon = tok.split(":", 1)[1]
        if after_colon:
            candidates.append(after_colon)
    return candidates


def token_looks_sensitive(tok: str) -> bool:
    """Check if a command argument token (or embedded `flag=path`) references a sensitive path."""
    if tok.startswith(("--exclude=", "--ignore=", "!", ":!", ":(exclude)")):
        return False  # names a file pattern to leave out (not --exclude-dir)
    for cand in extract_path_candidates(tok):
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
        if any(_is_env_file(m.lower()) for m in _DOTENV_TOKEN_RE.findall(cand)):
            return True
        if not cand.startswith("-") and is_sensitive_path(Path(cand)):
            return True
    return False
