"""Asks a language server that is already installed: where a name is defined, who uses it, what it is, and what is wrong.

Nothing is downloaded or installed. A server starts on the first question for its language, at most one per
language and project and `_MOST_SERVERS` for all projects together, and ends when nobody asked it anything for a
while, when another one needs its place, or when the app ends. Without an installed server `get_lsp` returns None
and every check behaves as before.

Lines and columns are counted from 1 here, in what goes in and what comes out. The servers count from 0.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from collections import OrderedDict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import unquote, urlsplit

from harnass import __version__
from harnass.end_program import end_with_children
from harnass.tools.project_python import main_folder, package_folders

#: Set to "off" to never start a language server. The tests do, so that the servers of the machine change nothing
OFF_ENV = "HARNASS_LSP"

# suffix: (language, languageId the server expects)
LANGUAGES: dict[str, tuple[str, str]] = {
    ".py": ("python", "python"),
    ".pyi": ("python", "python"),
    **dict.fromkeys((".js", ".mjs", ".cjs"), ("typescript", "javascript")),
    ".jsx": ("typescript", "javascriptreact"),
    **dict.fromkeys((".ts", ".mts", ".cts"), ("typescript", "typescript")),
    ".tsx": ("typescript", "typescriptreact"),
    ".go": ("go", "go"),
    ".rs": ("rust", "rust"),
    ".c": ("cpp", "c"),
    **dict.fromkeys((".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"), ("cpp", "cpp")),
}
_ALIASES = {"javascript": "typescript", "js": "typescript", "ts": "typescript", "c": "cpp", "c++": "cpp", "golang": "go"}

# language: the programs that can serve it, the best first. Only what is on PATH is used
SERVERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "python": (("pyright-langserver", "--stdio"), ("basedpyright-langserver", "--stdio"), ("pylsp",)),
    "typescript": (("typescript-language-server", "--stdio"),),
    "go": (("gopls",),),
    "rust": (("rust-analyzer",),),
    "cpp": (("clangd",),),
}
# The servers must not fetch anything from the internet, nor run code of the project to learn about it
_ENVIRONMENT: dict[str, dict[str, str]] = {
    # No GOFLAGS: go's own way reads a vendor folder and never writes go.mod
    "go": {"GOPROXY": "off", "GOTOOLCHAIN": "local"},
    # rustup would download the version that a project asks for, some hundred MB, only to answer that it is there
    "rust": {"CARGO_NET_OFFLINE": "true", "RUSTUP_AUTO_INSTALL": "0"},
}
# rust-analyzer asks cargo about the project, and cargo starts the compiler and the wrappers that the project's own
# settings name, with the environment they give. Only with nothing but these settings it runs no code of the project
_HARMLESS_CARGO = frozenset({"alias", "build", "doc", "http", "net", "profile", "target", "term"})
_HARMLESS_CARGO_BUILD = frozenset({"incremental", "jobs", "rustdocflags", "rustflags", "target", "target-dir"})
_AT_HOME = frozenset({"python", "typescript", "cpp"})  # they need no program that is chosen by the folder they run in
_RUST_SETTINGS = {
    "cargo": {"buildScripts": {"enable": False}},
    "procMacro": {"enable": False},
    "checkOnSave": False,
    "check": {"enable": False},
}
_OPTIONS: dict[str, dict[str, Any]] = {
    "typescript": {"disableAutomaticTypingAcquisition": True},
    "rust": _RUST_SETTINGS,
}

_MOST_SERVERS = 3  # at once, for all projects together: one takes 300 MB and more
_PLACE_S = 5.0  # how long a new one waits for a place, when all others are answering
_ANOTHER_S = 60.0  # one of another chat in the same project ends for a new one when it was not asked for so long
_FOUND_FOR_S = 60.0  # how long what is on PATH is believed
_START_S = 30.0  # a big project can take a while before the server answers its greeting
_ASK_S = 10.0
_WAIT_S = 5.0  # for diagnostics
_SETTLE_S = 0.15  # some servers send diagnostics twice in a row
_LOOK_AGAIN_S = 0.3  # what a server knows about the other files can be this old
_FAIR_WAIT_S = 1.0  # a shorter wait says nothing about a server
_MOST_IN_VAIN = 2  # waits without an answer, then nobody waits for that server until it is started again
_STOP_S = 1.5
_MAX_FAILURES = 3  # failed starts and crashes within _FAILURES_WINDOW_S, then the language rests
_FAILURES_WINDOW_S = 600.0
_MAX_MESSAGE = 16 * 1024 * 1024
_MAX_FILE = 1024 * 1024
_MAX_OPEN = 100
_MAX_FILES = 20  # per call of `diagnostics`
_MAX_LOCATIONS = 50
_MAX_SYMBOLS = 300
_MAX_DIAGNOSTICS = 200
_MAX_TEXT = 2000
_MAX_MESSAGE_CHARS = 500
_KEPT_LINES = 50

_SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
_KINDS = {
    1: "file", 2: "module", 3: "namespace", 4: "package", 5: "class", 6: "method", 7: "property", 8: "field",
    9: "constructor", 10: "enum", 11: "interface", 12: "function", 13: "variable", 14: "constant", 15: "string",
    16: "number", 17: "boolean", 18: "array", 19: "object", 20: "key", 21: "null", 22: "enum member",
    23: "struct", 24: "event", 25: "operator", 26: "type parameter",
}  # fmt: skip
# What a server says about a name that exists nowhere or a call with the wrong number of arguments.
# Pyright, pyflakes, TypeScript, gopls, rust-analyzer and clangd word it like this. "is not a known attribute of
# module" is left out: many packages make their names while they run
_SEMANTIC = re.compile(
    r"\bis not defined\b|\bundefined name\b|\bundefined: \S|\bcannot find (?:name|value|function|macro|type|struct)\b"
    r"|\buse of undeclared identifier\b|\bis unknown import symbol\b"
    r"|\bhas no exported member\b|\bunresolved import\b"
    r"|\bexpected (?:at least |at most )?\d+ (?:positional )?arguments?\b|\barguments? missing for parameters?\b"
    r"|\bno parameter named\b|\b(?:too many|too few|not enough) arguments\b"
    r"|\btakes \d+ (?:positional )?arguments? but \d+ (?:arguments? )?(?:were|was) (?:supplied|given)\b"
    r"|\bno matching function for call\b",
    re.IGNORECASE,
)
# Names that come with Node, a browser or a test runner. TypeScript does not know them until their types are installed
_FROM_ELSEWHERE = re.compile(
    r"\bdo you need to (?:install type definitions|change your target library)\b|\bcannot find name '(?:process|Buffer|global"
    r"|require|module|exports|__dirname|__filename|describe|suite|it|test|expect|before|after|beforeEach|afterEach|beforeAll"
    r"|afterAll|jest|vi)'",
    re.IGNORECASE,
)


class LspError(Exception):
    """The server could not answer."""


@dataclass(frozen=True)
class LspDiagnostic:
    path: str  # relative to the project, with /
    line: int
    col: int
    severity: str  # "error", "warning", "info" or "hint"
    message: str
    source: str
    code: str = ""


@dataclass(frozen=True)
class LspLocation:
    path: str  # relative to the project with /, or the full path of a file outside it
    line: int
    col: int
    end_line: int
    end_col: int


@dataclass(frozen=True)
class LspSymbol:
    name: str
    kind: str
    path: str
    line: int
    end_line: int
    container: str = ""
    name_line: int = field(default=0, compare=False)  # the name itself: a question is asked about this place
    name_col: int = field(default=0, compare=False)


def is_semantic(found: LspDiagnostic) -> bool:
    """Whether an error is about a name that exists nowhere or a wrong number of arguments.

    Such mistakes stop a program that has a correct syntax. Other findings, like a package that is not
    installed here, are often not the model's fault. Also these can be wrong, so they are only ever a hint.
    """
    return found.severity == "error" and bool(_SEMANTIC.search(found.message)) and not _FROM_ELSEWHERE.search(found.message)


# ------------------------------------------------------------------------- paths and addresses


def path_to_uri(path: str | os.PathLike[str], *, windows: bool | None = None) -> str:
    """The file:// address of a full path. Windows paths may also be read on other systems."""
    windows = sys.platform == "win32" if windows is None else windows
    pure = PureWindowsPath(path) if windows else PurePosixPath(path)
    return pure.as_uri()


def uri_to_path(uri: str, *, windows: bool | None = None) -> str:
    """The full path of a file:// address, as the system writes it. Servers write drives in several ways."""
    windows = sys.platform == "win32" if windows is None else windows
    parts = urlsplit(uri)
    if parts.scheme != "file":
        raise ValueError(f"not a file address: {uri[:100]}")
    path = unquote(parts.path)
    if not windows:
        return str(PurePosixPath(path))
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    if parts.netloc and parts.netloc != "localhost":
        path = f"//{parts.netloc}{path}"
    return str(PureWindowsPath(path))


def _key(path: str) -> str:
    """The same text for every way of writing one file."""
    return os.path.normcase(os.path.normpath(path))


def language_of(path: str | os.PathLike[str]) -> str | None:
    """The language of a file by its ending, or None when no server is known for it."""
    found = LANGUAGES.get(Path(path).suffix.lower())
    return found[0] if found else None


# ------------------------------------------------------------------------- installed servers

_found: dict[str, list[list[str]]] = {}
_found_at = 0.0


def installed(root: Path | None = None) -> dict[str, list[str]]:
    """The server program of each language that has one on PATH. Nothing is installed for this.

    One that lies inside the project `root` does not count: a project from somebody else must not choose what runs."""
    global _found_at
    if time.monotonic() - _found_at > _FOUND_FOR_S:
        _found.clear()
        _found_at = time.monotonic()
    chosen: dict[str, list[str]] = {}
    for language, choices in SERVERS.items():
        if language not in _found:
            _found[language] = [[program, *choice[1:]] for choice in choices for program in _on_path(choice[0])]
        for command in _found[language]:
            if root is None or not _lies_in(Path(command[0]), root):
                chosen[language] = command
                break
    return chosen


def _on_path(name: str) -> list[str]:
    """Every program of this name on PATH. A relative entry, or the folder that Windows looks into first, can be a project."""
    if os.path.isabs(name):
        return [name] if shutil.which(name) else []
    found = [shutil.which(name, path=folder) for folder in _path_entries()]
    return list(dict.fromkeys(program for program in found if program and os.path.isabs(program)))


def _path_entries() -> list[str]:
    return [folder for folder in os.environ.get("PATH", os.defpath).split(os.pathsep) if os.path.isabs(folder)]


def _lies_in(program: Path, root: Path) -> bool:
    return program.is_relative_to(root) or program.resolve().is_relative_to(root)


def _cargo_is_harmless(root: Path) -> bool:
    """Whether cargo starts nothing here that the project has chosen. What cannot be read counts as a no."""
    try:
        for folder in [root, *(entry for entry in root.iterdir() if entry.is_dir())]:
            for name in ("config.toml", "config"):
                if (file := folder / ".cargo" / name).is_file():
                    settings = tomllib.loads(file.read_text("utf-8"))
                    if set(settings) - _HARMLESS_CARGO or set(settings.get("build", {})) - _HARMLESS_CARGO_BUILD:
                        return False
                    if "codegen-backend" in str(settings):
                        return False
            for name in ("rust-toolchain.toml", "rust-toolchain"):
                if (file := folder / name).is_file() and re.search(r"\bpath\s*=", file.read_text("utf-8")):
                    return False
    except (OSError, ValueError, TypeError):
        return False
    return True


def forget_installed() -> None:
    """Look at PATH again on the next question."""
    global _found_at
    _found.clear()
    _found_at = 0.0


# ------------------------------------------------------------------------- one server

_live: set[int] = set()  # programs that run now, ended when Python ends however it ends
_places: dict[LspServer, LspManager] = {}  # the servers that start, run or end now


@atexit.register
def _end_leftovers() -> None:
    for pid in list(_live):
        _signal_group(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


def _signal_group(pid: int, number: int) -> None:
    """Send a signal to a server and everything it started."""
    if sys.platform == "win32":
        end_with_children(pid)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, number)


@dataclass
class _Document:
    path: str
    language_id: str
    version: int
    text: str
    sent: str  # what the server has: the text, or that with one more empty line at the end
    facts: tuple[int, int] = (0, 0)  # time and size of the file when it was read
    looked_twice: bool = False  # and nothing in the project has changed since


class LspServer:
    """One running language server, spoken to with JSON-RPC over its input and output."""

    def __init__(self, language: str, command: list[str], root: Path) -> None:
        self.language = language
        self.command = command
        self.root = root
        self.capabilities: dict[str, Any] = {}
        self.notes: deque[str] = deque(maxlen=_KEPT_LINES)  # what it writes for people
        self.last_used = time.monotonic()
        self.busy = 0  # questions under way
        self.problem = ""
        self.packages: list[str] = []  # where the packages of the project's Python lie, as far as the server knows
        self._process: asyncio.subprocess.Process | None = None
        self._readers: list[asyncio.Task[None]] = []
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._documents: OrderedDict[str, _Document] = OrderedDict()  # by _key of the path
        self._versions = itertools.count(1)  # over all documents, so that a late answer never fits a newer text
        self.on_disk: dict[str, tuple[str, int, int]] = {}  # the files it knows about: path, time and size
        self._looking = asyncio.Lock()
        self.found: dict[str, tuple[int, list[dict[str, Any]]]] = {}  # by _key: the version, and what is wrong in it
        self.in_vain = 0  # waits in a row that brought no answer
        self._pulse = asyncio.Event()

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None and not self.problem

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    # ------------------------------------------------------------------ start and end

    async def start(self, timeout_s: float | None = None) -> None:
        """Start the program and greet it. Raises LspError when it does not answer."""
        if sys.platform == "win32":
            command = self.command  # shutil.which found the .cmd or .exe; no shell is used
            spawn: dict[str, object] = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
        else:
            # The system ends the server if this app dies, even when it is killed
            guard = next(iter(_on_path("setpriv")), None)
            command = [*([guard, "--pdeathsig", "TERM", "--"] if guard else []), *self.command]
            spawn = {"start_new_session": True}
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._folder(),
                env=self._environment(),
                limit=64 * 1024,
                **spawn,  # type: ignore[arg-type]
            )
        except (OSError, ValueError) as exc:
            raise LspError(f"{Path(self.command[0]).name} could not be started: {exc}") from exc
        _live.add(self._process.pid)
        self._readers = [asyncio.create_task(self._read_messages()), asyncio.create_task(self._read_notes())]
        try:
            result = await self.request("initialize", self._greeting(), _START_S if timeout_s is None else timeout_s)
            self.capabilities = (result or {}).get("capabilities") or {}
            await self.notify("initialized", {})
        except BaseException:
            await self.stop()
            raise

    def _folder(self) -> Path:
        """Where the program runs. Not in the project, if it can do without: it could start a program that lies there,
        and Windows does not let go of a folder that a program runs in."""
        with contextlib.suppress(RuntimeError):
            if self.language in _AT_HOME and (home := Path.home()).is_dir():
                return home
        return self.root

    def _environment(self) -> dict[str, str]:
        """The environment of the app, without the programs of the project. Python servers start the first Python that
        they find, which would be that of the project when the app runs in its active environment."""
        folders = (self.root, main_folder(self.root))
        env = {
            name: value
            for name, value in os.environ.items()
            if name not in ("VIRTUAL_ENV", "CONDA_PREFIX") or not any(_lies_in(Path(value), folder) for folder in folders)
        }
        entries = [entry for entry in _path_entries() if not any(_lies_in(Path(entry), folder) for folder in folders)]
        return {**env, "PATH": os.pathsep.join(entries), **_ENVIRONMENT.get(self.language, {})}

    def _greeting(self) -> dict[str, Any]:
        uri = path_to_uri(self.root)
        return {
            "processId": os.getpid(),
            "clientInfo": {"name": "harnassLLM", "version": __version__},
            "rootUri": uri,
            "rootPath": str(self.root),
            "workspaceFolders": [{"uri": uri, "name": self.root.name or str(self.root)}],
            "initializationOptions": _OPTIONS.get(self.language, {}),
            "capabilities": {
                "general": {"positionEncodings": ["utf-16"]},
                "workspace": {"configuration": True, "workspaceFolders": True},
                "window": {"workDoneProgress": False},
                "textDocument": {
                    "synchronization": {"didSave": False, "willSave": False, "dynamicRegistration": False},
                    "definition": {"linkSupport": True},
                    "references": {},
                    "hover": {"contentFormat": ["plaintext", "markdown"]},
                    "signatureHelp": {"signatureInformation": {"documentationFormat": ["plaintext", "markdown"]}},
                    "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                    "publishDiagnostics": {"relatedInformation": False, "versionSupport": True},
                },
            },
        }

    async def stop(self) -> None:
        """Ask the server to end, then end it and what it started. Never leaves a program behind."""
        try:
            await self._stop()
        finally:
            _places.pop(self, None)

    async def _stop(self) -> None:
        process = self._process
        if process is None:
            return
        if self.running:
            with contextlib.suppress(LspError, asyncio.TimeoutError, ConnectionError):
                await self.request("shutdown", None, _STOP_S)
                await self.notify("exit", None)
        self.problem = self.problem or "It was stopped."
        if process.stdin is not None:
            with contextlib.suppress(OSError, RuntimeError):
                process.stdin.close()
        for number, grace_s in ((None, _STOP_S), (signal.SIGTERM, _STOP_S), (getattr(signal, "SIGKILL", None), 2.0)):
            if process.returncode is not None:
                break
            if number is not None:
                await asyncio.to_thread(_signal_group, process.pid, number)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(grace_s):
                    await process.wait()
        if sys.platform != "win32":
            _signal_group(process.pid, signal.SIGKILL)  # what it started and left behind
        with contextlib.suppress(TimeoutError):  # collected, so that no zombie stays
            async with asyncio.timeout(2.0):
                await process.wait()
        _live.discard(process.pid)
        for reader in self._readers:
            reader.cancel()
        await asyncio.gather(*self._readers, return_exceptions=True)
        self._fail_all(LspError(self.problem))

    # ------------------------------------------------------------------ messages

    async def request(self, method: str, params: Any, timeout_s: float | None = None) -> Any:
        """Ask the server and wait for its answer. A question that takes too long is called off."""
        if not self.running:
            raise LspError(self.problem or "It is not running.")
        number = next(self._ids)
        answer: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[number] = answer
        self.busy += 1
        try:
            async with asyncio.timeout(_ASK_S if timeout_s is None else timeout_s):
                await self._send({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
                message = await answer
        except TimeoutError:
            self._call_off(number)
            raise LspError(f"{method} took too long.") from None
        except asyncio.CancelledError:
            self._call_off(number)
            raise
        finally:
            self._waiting.pop(number, None)
            self.busy -= 1
            self.last_used = time.monotonic()
        if error := message.get("error"):
            raise LspError(str(error.get("message", error))[:300] if isinstance(error, dict) else str(error)[:300])
        return message.get("result")

    async def notify(self, method: str, params: Any) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _call_off(self, number: int) -> None:
        if self.running and number in self._waiting:
            with contextlib.suppress(Exception):
                self._write({"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": number}})

    async def _send(self, message: dict[str, Any]) -> None:
        if not self.running:
            raise LspError(self.problem or "It is not running.")
        try:
            self._write(message)
            assert self._process is not None and self._process.stdin is not None
            async with asyncio.timeout(_ASK_S):
                await self._process.stdin.drain()
        except (ConnectionError, RuntimeError, TimeoutError) as exc:
            raise LspError("It does not read what it is sent.") from exc

    def _write(self, message: dict[str, Any]) -> None:
        assert self._process is not None and self._process.stdin is not None
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        self._process.stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))

    async def _read_messages(self) -> None:
        """Read framed messages until the server ends."""
        assert self._process is not None and self._process.stdout is not None
        output = self._process.stdout
        try:
            while True:
                length = -1
                while True:
                    line = await output.readline()
                    if not line:
                        raise EOFError
                    line = line.strip()
                    if not line and length >= 0:
                        break
                    name, _, value = line.partition(b":")
                    if name.strip().lower() == b"content-length":
                        length = int(value.strip())
                if length > _MAX_MESSAGE:
                    while length > 0:  # far too long: read past it. Whoever waits for it gets no answer in time
                        length -= len(await output.readexactly(min(length, 1024 * 1024)))
                    continue
                with contextlib.suppress(ValueError):
                    message = json.loads(await output.readexactly(length))
                    if isinstance(message, dict):
                        self._receive(message)
        except (EOFError, asyncio.IncompleteReadError, ValueError, ConnectionError):
            pass
        code = self._process.returncode
        hint = next(iter(reversed(self.notes)), "")
        self.problem = self.problem or (
            f"The server ended{f' (code {code})' if code else ''}{f': {hint[:200]}' if hint else '.'}"
        )
        self._fail_all(LspError(self.problem))

    async def _read_notes(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        while True:
            try:
                raw = await self._process.stderr.readline()
            except ValueError:
                continue  # a very long line
            if not raw:
                return
            if line := raw[:500].decode("utf-8", "replace").strip():
                self.notes.append(line)

    def _receive(self, message: dict[str, Any]) -> None:
        number, method = message.get("id"), message.get("method")
        if isinstance(method, str):
            if number is not None:
                self._answer(number, method, message.get("params"))
            elif method == "textDocument/publishDiagnostics":
                self._take_diagnostics(message.get("params") or {})
        elif number in self._waiting and not self._waiting[number].done():
            self._waiting[number].set_result(message)

    def _answer(self, number: Any, method: str, params: Any) -> None:
        """Answer what the server asks the app. It waits for that, so every question gets an answer."""
        result: Any = None
        if method == "workspace/configuration":
            items = (params or {}).get("items") or []
            result = [self._settings(str(item.get("section") or "")) for item in items]
        elif method == "workspace/workspaceFolders":
            result = [{"uri": path_to_uri(self.root), "name": self.root.name or str(self.root)}]
        elif method not in ("client/registerCapability", "client/unregisterCapability", "window/workDoneProgress/create"):
            reply = {"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": f"{method} is not known"}}
            with contextlib.suppress(Exception):
                self._write(reply)
            return
        with contextlib.suppress(Exception):
            self._write({"jsonrpc": "2.0", "id": number, "result": result})

    def _settings(self, section: str) -> Any:
        if section == "rust-analyzer":
            return _RUST_SETTINGS
        if not self.packages or self.language != "python":
            return None
        # Not `pythonPath`: pyright starts that program to ask it for these folders. With any setting here, it looks
        # into a `src` folder only when it is told to
        analysis = {"extraPaths": self.packages, "autoSearchPaths": True}
        return {
            "python": {"analysis": analysis}, "basedpyright": {"analysis": analysis},
            "python.analysis": analysis, "basedpyright.analysis": analysis,
        }.get(section)  # fmt: skip

    def _take_diagnostics(self, params: dict[str, Any]) -> None:
        try:
            key = _key(uri_to_path(str(params.get("uri", ""))))
        except ValueError:
            return
        document, version = self._documents.get(key), params.get("version")
        if document is None or (isinstance(version, int) and version != document.version):
            return  # about a text that is not there any more
        found = [d for d in params.get("diagnostics") or [] if isinstance(d, dict)][:_MAX_DIAGNOSTICS]
        self.found[key] = (document.version, found)
        self._pulse.set()
        self._pulse = asyncio.Event()

    def _fail_all(self, error: LspError) -> None:
        for answer in self._waiting.values():
            if not answer.done():
                answer.set_exception(error)
        self._pulse.set()

    # ------------------------------------------------------------------ documents

    def supports(self, provider: str) -> bool:
        return bool(self.capabilities.get(provider))

    def text_of(self, key: str) -> str | None:
        document = self._documents.get(key)
        return document.text if document else None

    async def catch_up(self, root: Path, files: Iterable[Path] = ()) -> bool:
        """Tell the server which files came, changed or went since the last look, whoever did that. An open text hides
        the file on the disk, so the open ones that changed are sent again, except `files`, whose text follows anyway.
        Returns whether there was any news."""
        async with self._looking:
            open_now = [*(document.path for document in self._documents.values()), *map(str, files)]
            now = await asyncio.to_thread(_on_disk, root, self.language, open_now)
            packages = await asyncio.to_thread(package_folders, root) if self.language == "python" else []
            if other_packages := packages != self.packages:  # such as a new `.venv`. The server asks for its settings again
                self.packages = packages
                await self.notify("workspace/didChangeConfiguration", {"settings": {}})
            before, self.on_disk = self.on_disk, now
            changes = [(facts[0], 2 if key in before else 1) for key, facts in now.items() if before.get(key) != facts]
            changes += [(facts[0], 3) for key, facts in before.items() if key not in now]
            if changes:
                events = [{"uri": path_to_uri(path), "type": kind} for path, kind in changes]
                for document in self._documents.values():
                    document.looked_twice = False
                await self.notify("workspace/didChangeWatchedFiles", {"changes": events})
            follows = {_key(str(file)) for file in files}
            for key, document in list(self._documents.items()):
                if key in now and (key in follows or now[key][1:] == document.facts):
                    continue
                text = await asyncio.to_thread(_read, Path(document.path)) if key in now else None
                if text is not None:
                    await self.sync(Path(document.path), text, document.language_id)
                elif self._documents.pop(key, None):
                    await self.notify("textDocument/didClose", {"textDocument": {"uri": path_to_uri(document.path)}})
            return bool(changes) or other_packages

    async def sync(self, path: Path, text: str, language_id: str, *, again: bool = False) -> int:
        """Tell the server what the file holds now, if that is news to it. Returns the version that it has then.

        With `again` it looks once more at a text that it knows. Some servers only do that when something differs, so
        an empty line comes or goes at the end, where it changes nothing."""
        key, uri = _key(str(path)), path_to_uri(path)
        document = self._documents.get(key)
        facts = self.on_disk.get(key, (str(path), 0, 0))[1:]
        if document is not None and document.text == text and not again:
            self._documents.move_to_end(key)
            document.facts = facts
            return document.version
        version = next(self._versions)
        sent = f"{text}\n" if document is not None and document.sent == text else text
        if document is None:
            while len(self._documents) >= _MAX_OPEN:
                old, gone = self._documents.popitem(last=False)
                self.found.pop(old, None)
                await self.notify("textDocument/didClose", {"textDocument": {"uri": path_to_uri(gone.path)}})
            self._documents[key] = _Document(str(path), language_id, version, text, sent, facts)
            item = {"uri": uri, "languageId": language_id, "version": version, "text": sent}
            await self.notify("textDocument/didOpen", {"textDocument": item})
        else:
            document.version, document.text, document.sent, document.facts = version, text, sent, facts
            document.looked_twice = False
            self._documents.move_to_end(key)
            change = {"textDocument": {"uri": uri, "version": version}, "contentChanges": [{"text": sent}]}
            await self.notify("textDocument/didChange", change)
        return version

    def looked_twice(self, key: str) -> bool:
        return key in self._documents and self._documents[key].looked_twice

    def note_looked_twice(self, keys: Iterable[str]) -> None:
        for key in keys:
            if key in self._documents:
                self._documents[key].looked_twice = True

    def findings(self, key: str) -> list[dict[str, Any]] | None:
        """What is wrong in the text that the server has now, or None when it has not said anything about it yet."""
        document, (version, found) = self._documents.get(key), self.found.get(key, (0, []))
        return found if document is not None and version == document.version else None

    async def wait_published(self, wanted: dict[str, int], deadline: float) -> bool:
        """Wait until the server said something about these versions of the files, or the time is up."""
        loop = asyncio.get_running_loop()
        settled = False
        while self.running:
            pulse = self._pulse
            if all(self.found.get(key, (0,))[0] >= version for key, version in wanted.items()):
                if settled or loop.time() + _SETTLE_S > deadline:
                    return True
                settled = True
                with contextlib.suppress(TimeoutError):  # a second message may follow at once
                    async with asyncio.timeout(_SETTLE_S):
                        await pulse.wait()
                continue
            left = deadline - loop.time()
            if left <= 0:
                return False
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(left):
                    await pulse.wait()
        return False


# ------------------------------------------------------------------------- the manager


class LspManager:
    """The language servers of one project. All methods are safe to call off: a server that fails gives no answer."""

    def __init__(
        self, workspace_root: Path, config: Any, servers: dict[str, list[str]] | None = None, *, idle_s: float | None = None
    ) -> None:
        self.root = Path(workspace_root).resolve()
        self.config = config
        self.servers = installed(self.root) if servers is None else dict(servers)
        self.problem = ""  # the last trouble, for the logs
        self._idle_s = idle_s
        self._running: dict[str, LspServer] = {}
        self._starting: dict[str, asyncio.Task[LspServer | None]] = {}
        self._failures: dict[str, list[float]] = {}
        self._watcher: asyncio.Task[None] | None = None
        self._stopping: set[asyncio.Task[None]] = set()
        self._closed = False
        self.loop = asyncio.get_running_loop()

    @property
    def idle_s(self) -> float:
        return self._idle_s if self._idle_s is not None else float(getattr(self.config, "lsp_idle_seconds", 300))

    def available(self, language: str) -> bool:
        """Whether a server for this language is installed."""
        language = _ALIASES.get(language.lower(), language.lower())
        return language in self.servers

    def handles(self, path: str | os.PathLike[str]) -> bool:
        """Whether a server is installed for the language of this file."""
        language = language_of(path)
        return language is not None and language in self.servers

    def running(self) -> list[str]:
        """The languages whose server runs now."""
        return [language for language, server in self._running.items() if server.running]

    # ------------------------------------------------------------------ the questions

    async def definition(self, path: str | os.PathLike[str], line: int, col: int) -> list[LspLocation]:
        """Where the name at this place is defined."""
        found = await self._ask(path, "textDocument/definition", "definitionProvider", line, col)
        return self._locations(found)

    async def references(self, path: str | os.PathLike[str], line: int, col: int) -> list[LspLocation]:
        """Every place that uses the name at this place, its definition too."""
        found = await self._ask(
            path, "textDocument/references", "referencesProvider", line, col, {"context": {"includeDeclaration": True}}
        )
        return self._locations(found)

    async def hover(self, path: str | os.PathLike[str], line: int, col: int) -> str:
        """What the server says about the name at this place, often its type and documentation."""
        found = await self._ask(path, "textDocument/hover", "hoverProvider", line, col)
        return _clip(_plain((found or {}).get("contents") if isinstance(found, dict) else None))

    async def signature(self, path: str | os.PathLike[str], line: int, col: int) -> str:
        """The parameters of the call at this place."""
        found = await self._ask(path, "textDocument/signatureHelp", "signatureHelpProvider", line, col)
        if not isinstance(found, dict) or not found.get("signatures"):
            return ""
        signatures = found["signatures"]
        active = found.get("activeSignature") or 0
        chosen = signatures[active] if isinstance(active, int) and 0 <= active < len(signatures) else signatures[0]
        lines = [str(chosen.get("label", ""))]
        if documentation := _plain(chosen.get("documentation")):
            lines.append(documentation)
        lines += [str(other.get("label", "")) for other in signatures if other is not chosen][:3]
        return _clip("\n".join(line for line in lines if line))

    async def symbols(self, path: str | os.PathLike[str]) -> list[LspSymbol]:
        """The classes, functions and other names that a file defines, with the lines they take."""
        file = self._file(path)
        if file is None:
            return []
        found = await self._ask(file, "textDocument/documentSymbol", "documentSymbolProvider")
        symbols: list[LspSymbol] = []
        shown = self._shown(str(file))
        text = next((t for s in self._running.values() if (t := s.text_of(_key(str(file)))) is not None), None)

        def walk(items: Iterable[Any], container: str) -> None:
            for item in items:
                if len(symbols) >= _MAX_SYMBOLS or not isinstance(item, dict):
                    return
                kind = _KINDS.get(item.get("kind", 0), "symbol")
                if "location" in item:  # the flat form
                    place = item["location"].get("range", {})
                    where = self._place(item["location"].get("uri", ""))
                    outer = item.get("containerName") or ""
                else:
                    place, where, outer = item.get("range", {}), shown, container
                start, end = place.get("start", {}), place.get("end", {})
                name = (item.get("selectionRange") or {}).get("start") or start
                symbols.append(
                    LspSymbol(
                        str(item.get("name", "")), kind, where, start.get("line", 0) + 1, end.get("line", 0) + 1, outer,
                        name.get("line", 0) + 1, _column(text, name.get("line", 0), name.get("character", 0)),
                    )  # fmt: skip
                )
                walk(item.get("children") or [], f"{container}.{item.get('name')}" if container else str(item.get("name")))

        walk(found if isinstance(found, list) else [], "")
        return symbols

    async def diagnostics(
        self, paths: Iterable[str | os.PathLike[str]], *, wait_s: float = _WAIT_S
    ) -> list[LspDiagnostic]:
        """What the servers find wrong in these files, as they are on the disk now. Waits at most `wait_s`."""
        groups: dict[str, list[Path]] = {}
        for path in paths:
            file = self._file(path)
            language = language_of(file) if file else None
            if file is not None and language in self.servers and sum(map(len, groups.values())) < _MAX_FILES:
                groups.setdefault(language, []).append(file)
        if not groups:
            return []
        deadline = self.loop.time() + wait_s
        results = await asyncio.gather(*(self._diagnose(lang, files, deadline) for lang, files in groups.items()))
        return [found for result in results for found in result][:_MAX_DIAGNOSTICS]

    async def _diagnose(self, language: str, files: list[Path], deadline: float) -> list[LspDiagnostic]:
        server = self._running.get(language)
        if server is not None and server.running and server.in_vain >= _MOST_IN_VAIN:
            return []  # it is not used now, so it ends when it has been idle for a while, and starts afresh
        server = await self._server(language, deadline)
        if server is None:
            return []
        server.busy += 1
        try:
            found = await self._look(server, files, deadline)
            if any(is_semantic(item) for item in found) and not all(server.looked_twice(_key(str(file))) for file in files):
                # It may not have seen yet what changed around these files. Only what it says twice is passed on
                await asyncio.sleep(_LOOK_AGAIN_S)
                sure = await self._look(server, files, deadline, again=True)
                found = [item for item in found if item in sure or not is_semantic(item)]
            return found
        except LspError as exc:
            self.problem = str(exc)
            return []
        finally:
            server.busy -= 1
            server.last_used = time.monotonic()

    async def _look(self, server: LspServer, files: list[Path], deadline: float, *, again: bool = False) -> list[LspDiagnostic]:
        """What the server says about the files as they are on the disk now. Nothing about a file without an answer in time."""
        began, answered = self.loop.time(), False
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout_at(deadline):
                news = await server.catch_up(self.root, files)
                wanted = {}
                for file in files:
                    text = await asyncio.to_thread(_read, file)
                    if text is not None:
                        wanted[_key(str(file))] = await server.sync(
                            file, text, LANGUAGES[file.suffix.lower()][1], again=again or news
                        )  # fmt: skip
                if again and not news:
                    server.note_looked_twice(wanted)
            answered = await server.wait_published(wanted, deadline)
        if answered:
            server.in_vain = 0
        elif not again and self.loop.time() - began >= _FAIR_WAIT_S:
            server.in_vain += 1
            self.problem = "It gave no answer in time."
        return [item for file in files for item in self._converted(server, _key(str(file)), str(file))]

    def _converted(self, server: LspServer, key: str, full: str) -> list[LspDiagnostic]:
        found = []
        text = server.text_of(key)
        for item in server.findings(key) or []:
            start = (item.get("range") or {}).get("start") or {}
            line = int(start.get("line", 0))
            code = item.get("code")
            found.append(
                LspDiagnostic(
                    self._shown(full),
                    line + 1,
                    _column(text, line, int(start.get("character", 0))),
                    _SEVERITY.get(item.get("severity", 2), "warning"),
                    str(item.get("message", ""))[:_MAX_MESSAGE_CHARS],
                    str(item.get("source") or Path(server.command[0]).stem),
                    "" if code is None else str(code.get("value", "")) if isinstance(code, dict) else str(code),
                )
            )
        return found

    async def _ask(
        self,
        path: str | os.PathLike[str],
        method: str,
        provider: str,
        line: int | None = None,
        col: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Any:
        """Send a question about a place in a file to its server. Nothing when there is none or it fails."""
        file = self._file(path)
        language = language_of(file) if file else None
        if file is None or language not in self.servers:
            return None
        deadline = self.loop.time() + _START_S
        server = await self._server(language, deadline)
        if server is None or not server.supports(provider):
            return None
        server.busy += 1
        try:
            async with asyncio.timeout(_ASK_S):
                await server.catch_up(self.root, [file])
                text = await asyncio.to_thread(_read, file)
                if text is None:
                    return None
                await server.sync(file, text, LANGUAGES[file.suffix.lower()][1])
            params: dict[str, Any] = {"textDocument": {"uri": path_to_uri(file)}, **(extra or {})}
            if line is not None:
                params["position"] = _position(text, line, col or 1)
            return await server.request(method, params)
        except (LspError, TimeoutError) as exc:
            self.problem = str(exc) or "It does not read what it is sent."
            return None
        finally:
            server.busy -= 1
            server.last_used = time.monotonic()

    # ------------------------------------------------------------------ results

    def _locations(self, found: Any) -> list[LspLocation]:
        items = found if isinstance(found, list) else [found] if isinstance(found, dict) else []
        places = []
        for item in items[:_MAX_LOCATIONS]:
            if not isinstance(item, dict):
                continue
            uri = item.get("targetUri", item.get("uri", ""))
            place = item.get("targetSelectionRange") or item.get("targetRange") or item.get("range") or {}
            start, end = place.get("start") or {}, place.get("end") or {}
            try:
                full = uri_to_path(str(uri))
            except ValueError:
                continue
            text = next((s.text_of(_key(full)) for s in self._running.values() if s.text_of(_key(full)) is not None), None)
            places.append(
                LspLocation(
                    self._shown(full),
                    int(start.get("line", 0)) + 1,
                    _column(text, int(start.get("line", 0)), int(start.get("character", 0))),
                    int(end.get("line", 0)) + 1,
                    _column(text, int(end.get("line", 0)), int(end.get("character", 0))),
                )
            )
        return places

    def _place(self, uri: str) -> str:
        try:
            return self._shown(uri_to_path(uri))
        except ValueError:
            return uri

    def _shown(self, full: str) -> str:
        """A path inside the project relative to it, with /. Other paths stay whole."""
        base = _key(str(self.root))
        if _key(full) == base or _key(full).startswith(base.rstrip(os.sep) + os.sep):
            return Path(os.path.relpath(full, self.root)).as_posix()
        return full

    def _file(self, path: str | os.PathLike[str]) -> Path | None:
        """The file in the project that a question is about. Files outside it are not opened."""
        file = Path(path)
        file = (file if file.is_absolute() else self.root / file).resolve()
        if not file.is_relative_to(self.root) or not file.is_file():
            return None
        return file

    # ------------------------------------------------------------------ servers

    async def _server(self, language: str, deadline: float) -> LspServer | None:
        """The running server of a language, started now if needed. A start goes on after the time is up."""
        if self._closed:
            return None
        server = self._running.get(language)
        if server is not None and server.running:
            server.last_used = time.monotonic()
            return server
        if server is not None:  # it ended by itself
            self._running.pop(language, None)
            self._failures.setdefault(language, []).append(time.monotonic())
            await self._end(server)
        task = self._starting.get(language)
        if task is None:
            failures = [t for t in self._failures.get(language, []) if time.monotonic() - t < _FAILURES_WINDOW_S]
            self._failures[language] = failures
            if len(failures) >= _MAX_FAILURES:
                return None  # it keeps failing, like a stand-in program of a tool that is not installed; later again
            task = self._starting[language] = asyncio.create_task(self._start(language))
        try:
            async with asyncio.timeout(max(0.0, deadline - self.loop.time())):
                return await asyncio.shield(task)
        except TimeoutError:
            return None

    async def _start(self, language: str) -> LspServer | None:
        server = LspServer(language, self.servers[language], self.root)
        try:
            if language == "rust" and not await asyncio.to_thread(_cargo_is_harmless, self.root):
                self.problem = "The project's own cargo settings can start other programs."
                return None
            if not await _take_place(server, self):
                self.problem = "All other language servers are answering."
                return None
            server.on_disk = await asyncio.to_thread(_on_disk, self.root, language)  # what comes later is news to it
            if language == "python":
                server.packages = await asyncio.to_thread(package_folders, self.root)
            await server.start()
        except LspError as exc:
            self.problem = str(exc)
            self._failures.setdefault(language, []).append(time.monotonic())
            return None
        finally:
            self._starting.pop(language, None)
            if not server.running:
                _places.pop(server, None)
        if self._closed:
            await self._end(server)
            return None
        self._running[language] = server
        if self._watcher is None or self._watcher.done():
            self._watcher = asyncio.create_task(self._watch_idle())
        return server

    async def _watch_idle(self) -> None:
        """End the servers that nobody asked anything for a while."""
        while self._running:
            await asyncio.sleep(max(0.05, min(self.idle_s / 4, 30.0)))
            now = time.monotonic()
            for language, server in list(self._running.items()):
                if not server.running or (server.busy == 0 and now - server.last_used >= self.idle_s):
                    self._running.pop(language, None)
                    await self._end(server)

    async def give_up(self, server: LspServer) -> None:
        """End a server whose place another one needs. The next question starts it again."""
        self._running.pop(server.language, None)
        await self._end(server)

    async def _end(self, server: LspServer) -> None:
        """Stop a server. Being called off does not interrupt that, and `shutdown` waits for it."""
        task = asyncio.create_task(server.stop())
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)
        await asyncio.shield(task)

    async def shutdown(self) -> None:
        """End every server of this project."""
        self._closed = True
        starting = list(self._starting.values())
        for task in starting:
            task.cancel()
        await asyncio.gather(*starting, return_exceptions=True)
        if self._watcher is not None:
            self._watcher.cancel()
            await asyncio.gather(self._watcher, return_exceptions=True)
        servers, self._running = list(self._running.values()), {}
        await asyncio.gather(*(server.stop() for server in servers), *self._stopping, return_exceptions=True)


# ------------------------------------------------------------------------- one manager per project

_managers: dict[Path, LspManager] = {}


async def _take_place(server: LspServer, manager: LspManager) -> bool:
    """Wait until a server may start, and end the one for it that was not asked for the longest time.

    One that is just answering never ends for another one. Returns False when all are, for too long."""
    for gone in {m for m in _places.values() if m.loop.is_closed()}:
        _end_the_hard_way(gone)
    until = manager.loop.time() + _PLACE_S
    while True:
        idle = [s for s, m in _places.items() if m._running.get(s.language) is s and not s.busy and m.loop is manager.loop]
        # Each chat in a worktree has a folder of its own, and would keep one for the same project
        project, now = main_folder(manager.root), time.monotonic()
        others = [
            s for s in idle
            if s.language == server.language and main_folder(s.root) == project and now - s.last_used >= _ANOTHER_S
        ]  # fmt: skip
        if not others and len(_places) < _MOST_SERVERS:
            _places[server] = manager  # nothing waits between the look and this, so no two take the same place
            return True
        if chosen := min(others or idle, key=lambda s: (s.running, s.last_used), default=None):
            await _places[chosen].give_up(chosen)
        elif manager.loop.time() >= until:
            return False
        else:
            await asyncio.sleep(0.05)


def get_lsp(workspace_root: Path, config: Any) -> LspManager | None:
    """The language servers of a project, or None when they are turned off or none is installed.

    Must be called while the app's event loop runs. Nothing starts until the first question.
    """
    if os.environ.get(OFF_ENV, "").lower() in ("off", "0", "no") or not getattr(config, "lsp_enabled", True):
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    root = Path(workspace_root).resolve()
    servers = installed(root)
    if not servers:
        return None
    manager = _managers.get(root)
    if manager is not None and (manager.loop is not loop or manager._closed):
        _end_the_hard_way(manager)
        manager = None
    if manager is None:
        manager = _managers[root] = LspManager(root, config, servers)
    manager.config = config
    manager.servers = servers
    return manager


def _end_the_hard_way(manager: LspManager) -> None:
    """End the programs of a manager whose event loop is gone."""
    for server in [s for s, m in _places.items() if m is manager]:
        _places.pop(server, None)
    for server in manager._running.values():
        if server.pid is not None and server.pid in _live:
            _signal_group(server.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            _live.discard(server.pid)


async def close(folder: Path) -> None:
    """End the language servers of a folder that goes away. Windows keeps a folder while a program uses it."""
    root = Path(folder).resolve()
    managers = [_managers.pop(known) for known in list(_managers) if known.is_relative_to(root)]
    here = [manager for manager in managers if manager.loop is asyncio.get_running_loop()]
    for manager in managers:
        if manager not in here:
            _end_the_hard_way(manager)
    await asyncio.gather(*(manager.shutdown() for manager in here), return_exceptions=True)


async def shutdown_all() -> None:
    """End every language server, for the end of the app."""
    managers = list(_managers.values())
    _managers.clear()
    await asyncio.gather(*(m.shutdown() for m in managers), return_exceptions=True)


# ------------------------------------------------------------------------- helpers


def _on_disk(root: Path, language: str, also: Iterable[str] = ()) -> dict[str, tuple[str, int, int]]:
    """The files of a language in a project, and those in `also`, by _key: path, time and size."""
    from harnass.tools.written_files import walk  # here, because the tools import this module

    found: dict[str, tuple[str, int, int]] = {}
    for entry in walk(root):
        if LANGUAGES.get(os.path.splitext(entry.name)[1].lower(), ("",))[0] == language:
            with contextlib.suppress(OSError):
                facts = entry.stat(follow_symlinks=False)
                found[_key(entry.path)] = (entry.path, facts.st_mtime_ns, facts.st_size)
    for path in also:  # also in a folder that the walk leaves out, and exactly: Windows lists the time a little late
        found.pop(_key(path), None)
        with contextlib.suppress(OSError):
            facts = os.stat(path)
            found[_key(path)] = (path, facts.st_mtime_ns, facts.st_size)
    return found


def _read(file: Path) -> str | None:
    try:
        if file.stat().st_size > _MAX_FILE:
            return None
        text = file.read_bytes().decode("utf-8", "replace")
    except OSError:
        return None
    return None if "\0" in text else text


def _position(text: str, line: int, col: int) -> dict[str, int]:
    """A place counted from 1 in characters, as the server counts it: from 0, in UTF-16 units."""
    lines = text.split("\n")
    index = min(max(line, 1), max(len(lines), 1)) - 1
    before = lines[index][: max(col, 1) - 1] if lines else ""
    return {"line": index, "character": len(before.encode("utf-16-le")) // 2}


def _column(text: str | None, line: int, units: int) -> int:
    """The column counted from 1 in characters, of a place the server gave in UTF-16 units."""
    if text is None:
        return units + 1
    lines = text.split("\n")
    if not 0 <= line < len(lines):
        return units + 1
    encoded = lines[line].encode("utf-16-le")[: units * 2]
    return len(encoded.decode("utf-16-le", "ignore")) + 1


def _plain(contents: Any) -> str:
    """The text of the forms a server may use for hover and documentation."""
    if contents is None:
        return ""
    if isinstance(contents, str):
        return contents.strip()
    if isinstance(contents, list):
        return "\n".join(part for part in map(_plain, contents) if part)
    if isinstance(contents, dict):
        return str(contents.get("value", "")).strip()
    return ""


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 3].rstrip() + "..."
