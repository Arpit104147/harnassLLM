"""Keeps the keys of the user in the password store of the system, where they are encrypted.

On Linux that is the Secret Service (GNOME Keyring, KWallet), on a Mac the Keychain, on Windows the Credential
Manager. Every step runs in a program of its own with a time limit: a locked store waits for its password, and
a system library must not load into the app. Keys go through pipes, never through arguments that others can see.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import subprocess
import sys
from typing import Any

COMMAND = "key-store"
MARK = "@store"  # stands in settings.json in place of a key that is in the store
OFF = "HARNASS_KEY_STORE"  # "off" keeps keys in the file, such as in tests
_SERVICE = "harnassLLM"
# What a packed app sets for itself would make the system's libraries mix with ours. And others could read the password
_NOT_FOR_THE_HELPER = ("LD_LIBRARY_PATH", "LD_PRELOAD", "GIO_MODULE_DIR", "GTK_PATH", "GI_TYPELIB_PATH", "HARNASS_AUTH_TOKEN")


class KeyStore:
    """The store of this computer. `folder` keeps the keys of two copies of the app apart."""

    def __init__(self, folder: str, *, seconds: float = 20) -> None:
        self._folder, self._seconds = folder, seconds

    def _ask(self, action: str, items: dict[str, str]) -> dict[str, Any]:
        if os.environ.get(OFF, "").lower() == "off":
            return {}
        program = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "harnass"]
        names = {f"{self._folder}#{name}": value for name, value in items.items()}
        environment = {k: v for k, v in os.environ.items() if k not in _NOT_FOR_THE_HELPER}
        try:
            done = subprocess.run(
                [*program, COMMAND], input=json.dumps({"action": action, "items": names}), capture_output=True, text=True,
                timeout=self._seconds, env=environment, check=False,
            )  # fmt: skip
            answer = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return {}
        start = len(self._folder) + 1
        return {name[start:]: value for name, value in answer.items()} if isinstance(answer, dict) else {}

    def get(self, names: list[str]) -> dict[str, str]:
        """Return the keys that are there. The others are missing, also when the store stays locked."""
        found = self._ask("get", dict.fromkeys(names, ""))
        return {name: value for name, value in found.items() if isinstance(value, str) and value}

    def put(self, keys: dict[str, str]) -> set[str]:
        """Save keys, and return the names of those that could be read again afterwards."""
        self._ask("put", keys)
        back = self.get(list(keys))
        return {name for name, value in keys.items() if back.get(name) == value}

    def delete(self, names: list[str]) -> None:
        """Forget keys."""
        self._ask("delete", dict.fromkeys(names, ""))


# ------------------------------------------------------------ the helper program


class _Attribute(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("type", ctypes.c_int)]


class _Schema(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p), ("flags", ctypes.c_int), ("attributes", _Attribute * 32),
        ("reserved", ctypes.c_int), ("more", ctypes.c_void_p * 7),
    ]  # fmt: skip


def _linux(action: str, name: str, secret: str) -> str | bool:
    lib = ctypes.CDLL("libsecret-1.so.0")
    schema = _Schema(b"com.arpit104147.harnassllm.Key", 0)
    schema.attributes[0] = _Attribute(b"name", 0)
    pointer, text = ctypes.c_void_p, ctypes.c_char_p
    problem = pointer()
    rest = (pointer(None), ctypes.byref(problem), text(b"name"), text(name.encode()), pointer(None))
    if action == "put":
        lib.secret_password_store_sync.restype = ctypes.c_int
        label = text(f"{_SERVICE}: {name.rpartition('#')[2]}".encode())
        return bool(lib.secret_password_store_sync(ctypes.byref(schema), text(b"default"), label, text(secret.encode()), *rest))
    if action == "delete":
        lib.secret_password_clear_sync.restype = ctypes.c_int
        return bool(lib.secret_password_clear_sync(ctypes.byref(schema), *rest))
    lib.secret_password_lookup_sync.restype = ctypes.c_char_p
    found = lib.secret_password_lookup_sync(ctypes.byref(schema), *rest)
    return found.decode() if found and not problem.value else ""


def _mac(action: str, name: str, secret: str) -> str | bool:
    # In its own prompt, "security" reads commands from a pipe, so the key is in no list of processes
    quoted = {k: v.replace("\\", "\\\\").replace('"', '\\"') for k, v in (("name", name), ("secret", secret))}
    place = f'-a "{quoted["name"]}" -s "{_SERVICE}"'
    line = {
        "put": f'add-generic-password -U {place} -w "{quoted["secret"]}"',
        "delete": f"delete-generic-password {place}",
        "get": f"find-generic-password {place} -w",
    }[action]
    done = subprocess.run(["/usr/bin/security", "-i"], input=line + "\n", capture_output=True, text=True, timeout=15, check=False)
    if action != "get":
        return done.returncode == 0
    lines = done.stdout.strip().splitlines()
    return lines[-1].removeprefix("security> ").strip() if done.returncode == 0 and lines else ""


class _Credential(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_uint32), ("type", ctypes.c_uint32), ("target", ctypes.c_wchar_p), ("comment", ctypes.c_wchar_p),
        ("written", ctypes.c_uint64), ("size", ctypes.c_uint32), ("blob", ctypes.c_void_p), ("persist", ctypes.c_uint32),
        ("attribute_count", ctypes.c_uint32), ("attributes", ctypes.c_void_p), ("alias", ctypes.c_wchar_p), ("user", ctypes.c_wchar_p),
    ]  # fmt: skip


def _windows(action: str, name: str, secret: str) -> str | bool:
    api = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    target, generic, this_computer = f"{_SERVICE}:{name}", 1, 2
    if action == "put":
        raw = secret.encode("utf-8")
        blob = ctypes.create_string_buffer(raw, len(raw))
        entry = _Credential(type=generic, target=target, size=len(raw), blob=ctypes.cast(blob, ctypes.c_void_p), persist=this_computer, user=_SERVICE)
        return bool(api.CredWriteW(ctypes.byref(entry), 0))
    if action == "delete":
        return bool(api.CredDeleteW(target, generic, 0))
    found = ctypes.POINTER(_Credential)()
    if not api.CredReadW(target, generic, 0, ctypes.byref(found)):
        return ""
    value = ctypes.string_at(found.contents.blob, found.contents.size).decode("utf-8")
    api.CredFree(found)
    return value


def main() -> int:
    """Do what the app asks for on standard input, and answer with one line."""
    asked = json.loads(sys.stdin.read())
    act = {"win32": _windows, "darwin": _mac}.get(sys.platform, _linux)
    answer: dict[str, str | bool] = {}
    for name, secret in asked["items"].items():
        try:
            answer[name] = act(asked["action"], name, secret)
        except (OSError, AttributeError, subprocess.SubprocessError, UnicodeError):
            answer[name] = ""
    print(json.dumps(answer))
    return 0
