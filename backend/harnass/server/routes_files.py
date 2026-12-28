"""Routes of the editor: the folders of a project, and reading, saving and changing its files.

It is the user who asks, so nothing here goes through the permissions of the model, and nothing
read here reaches a model. Every path is one inside a project that the app knows.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from harnass.in_place import put_in_place
from harnass.permissions.protected import is_within_workspace
from harnass.tools.fs import _IGNORED_DIRS, _LINE_RE, _dominant_line_ending, decode_text


MAX_TEXT_BYTES = 2 * 1024 * 1024
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_MAX_ENTRIES = 2_000
_MAX_COUNTED = 100_000
HIDDEN_NAMES = _IGNORED_DIRS | {".harness", ".mypy_cache", ".ruff_cache", ".tox", ".idea", ".DS_Store"}
_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)
_ENCODING_NAMES = {"cp1252": "Windows-1252", "latin-1": "Latin-1"}
_save_lock = threading.Lock()


class FileEntry(BaseModel):
    """A file or folder in one folder of the tree."""

    name: str
    path: str
    folder: bool
    #: A link that leads out of the project, which cannot be opened
    outside: bool = False


class FolderResponse(BaseModel):
    path: str
    entries: list[FileEntry]
    #: How many are not listed
    more: int = 0


class FileResponseModel(BaseModel):
    """A file as the editor shows it."""

    path: str
    kind: Literal["text", "image", "binary", "large"]
    version: str
    size: int
    #: With "\n" as the only line ending
    text: str = ""
    encoding: str = "utf-8"
    line_ending: Literal["lf", "crlf", "mixed"] = "lf"
    writable: bool = True


class PathRequest(BaseModel):
    workspace_root: str
    path: str


class VersionsRequest(BaseModel):
    workspace_root: str
    paths: list[str]


class VersionsResponse(BaseModel):
    #: By path, the version on disk, or null if there is no such file
    versions: dict[str, str | None]


class SaveRequest(PathRequest):
    text: str
    #: The version that the text started from
    version: str
    #: Save as UTF-8, although the file had another encoding
    utf8: bool = False


class SaveResponse(BaseModel):
    version: str
    encoding: str


class NewRequest(PathRequest):
    folder: bool = False


class RenameRequest(PathRequest):
    new_path: str


class DeleteInfoResponse(BaseModel):
    folder: bool
    #: How many files a folder holds
    files: int = 0


class DeleteRequest(PathRequest):
    #: The number of files that the user was told
    files: int = 0
    #: Delete for good, because there is no trash for this file
    permanent: bool = False


def _version_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:32]


@contextmanager
def _plain_errors() -> Iterator[None]:
    """Turn what the system says into a sentence."""
    try:
        yield
    except FileNotFoundError as exc:
        raise HTTPException(404, "This file or folder is not there any more.") from exc
    except FileExistsError as exc:
        raise HTTPException(409, "There is already a file or folder with this name.") from exc
    except PermissionError as exc:
        raise HTTPException(403, "You have no right to do this with this file or folder.") from exc
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise HTTPException(507, "The disk is full. Nothing was changed.") from exc
        raise HTTPException(400, f"That did not work: {exc.strerror or exc}.") from exc


def _inside(root: Path, raw: str, *, allow_root: bool = False) -> Path:
    """Return the place of `raw` in the project, with links in its folders followed.

    The last part is kept as it is, so that renaming or deleting a link does not touch its target.
    """
    parts = PurePosixPath(raw).parts
    if raw.startswith(("/", "~")) or "\x00" in raw or ".." in parts:
        raise HTTPException(403, "Only paths inside the project are possible.")
    if not parts:
        if allow_root:
            return root
        raise HTTPException(400, "Give a name.")
    target = root.joinpath(*parts)
    place = target.parent.resolve() / target.name
    # The second check follows a link at the end
    if not is_within_workspace(place.parent, root) or not is_within_workspace(place, root):
        raise HTTPException(403, "This leads out of the project.")
    return place


def _regular_file(path: Path) -> os.stat_result:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise HTTPException(400, "This is not a normal file.")
    return info


def _disk_version(path: Path) -> str:
    info = _regular_file(path)
    if info.st_size > MAX_TEXT_BYTES:
        return f"{info.st_size}-{info.st_mtime_ns}"
    return _version_of(path.read_bytes())


def _image_type(raw: bytes) -> str | None:
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return next((mime for signature, mime in _IMAGE_SIGNATURES if raw.startswith(signature)), None)


def _writable(path: Path) -> bool:
    return bool(path.stat().st_mode & 0o222) and os.access(path, os.W_OK)


def _read(path: Path, shown: str) -> FileResponseModel:
    info = _regular_file(path)
    with path.open("rb") as handle:
        head = handle.read(16)
    image = _image_type(head)
    if image and info.st_size <= _MAX_IMAGE_BYTES:
        return FileResponseModel(path=shown, kind="image", version=_disk_version(path), size=info.st_size)
    if info.st_size > MAX_TEXT_BYTES:
        return FileResponseModel(path=shown, kind="large", version=_disk_version(path), size=info.st_size)
    raw = path.read_bytes()
    if b"\x00" in raw:
        return FileResponseModel(path=shown, kind="binary", version=_version_of(raw), size=len(raw))
    text, encoding = decode_text(raw)
    crlf, cr, lf = text.count("\r\n"), text.count("\r"), text.count("\n")
    ending: Literal["lf", "crlf", "mixed"] = "lf"
    if cr:
        ending = "crlf" if crlf == cr == lf else "mixed"
    return FileResponseModel(
        path=shown,
        kind="text",
        version=_version_of(raw),
        size=len(raw),
        text=text.replace("\r\n", "\n").replace("\r", "\n"),
        encoding=encoding,
        line_ending=ending,
        writable=_writable(path),
    )


def _with_endings_of(text: str, old: str) -> str:
    """Give `text`, which only has "\n", the line endings of the old content."""
    if "\r" not in old:
        return text
    # Only the lines that end; what follows the last ending is not one of them
    before = [ln for ln in _LINE_RE.findall(old) if ln.endswith(("\r", "\n"))]
    after = text.split("\n")
    lines, last = after[:-1], after[-1]
    plain = [ln.rstrip("\r\n") for ln in before]
    endings = [ln[len(p) :] for ln, p in zip(before, plain, strict=True)]
    usual = _dominant_line_ending(old)
    if old.count("\n") == 0:
        usual = "\r"
    # Lines that stayed the same at the start and at the end keep their own endings
    head = 0
    while head < min(len(lines), len(before)) and lines[head] == plain[head]:
        head += 1
    tail = 0
    while tail < min(len(lines), len(before)) - head and lines[-1 - tail] == plain[-1 - tail]:
        tail += 1
    out = []
    for at, line in enumerate(lines):
        if at < head:
            out.append(line + endings[at])
        elif at >= len(lines) - tail:
            out.append(line + endings[at - len(lines)])
        else:
            out.append(line + usual)
    return "".join(out) + last


def _write_whole(path: Path, data: bytes) -> None:
    """Replace the content in one step, keeping the rights of the file."""
    info = path.stat()
    handle, draft = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".harnass-save")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            if hasattr(os, "fchown"):  # not on Windows, where a file takes the rights of its folder
                with suppress(OSError):
                    os.fchown(out.fileno(), info.st_uid, info.st_gid)
                os.fchmod(out.fileno(), stat.S_IMODE(info.st_mode))
            if hasattr(os, "listxattr"):  # only on Linux
                with suppress(OSError):
                    for name in os.listxattr(path):
                        os.setxattr(out.fileno(), name, os.getxattr(path, name))
            os.fsync(out.fileno())
        put_in_place(draft, path)
    finally:
        with suppress(OSError):
            os.unlink(draft)


def _save(path: Path, body: SaveRequest) -> SaveResponse:
    changed = HTTPException(409, "The file was changed on disk in the meantime.")
    with _save_lock:
        try:
            _regular_file(path)
        except FileNotFoundError as exc:
            raise changed from exc
        raw = path.read_bytes()
        if _version_of(raw) != body.version:
            raise changed
        if not _writable(path):
            raise HTTPException(403, "This file cannot be written. Its rights do not allow it.")
        old, encoding = decode_text(raw)
        text = _with_endings_of(body.text.replace("\r\n", "\n"), old)
        if body.utf8:
            encoding = "utf-8"
        try:
            data = text.encode(encoding)
        except UnicodeEncodeError as exc:
            if exc.encoding == "utf-8":
                raise HTTPException(422, "The text holds a broken character, which cannot be saved.") from exc
            name = _ENCODING_NAMES.get(encoding, encoding)
            raise HTTPException(
                422, f"This file is saved as {name}, which has no sign for “{text[exc.start]}”."
            ) from exc
        _write_whole(path, data)
    return SaveResponse(version=_version_of(data), encoding=encoding)


def _list(root: Path, folder: Path, shown: str, hidden: bool) -> FolderResponse:
    entries: list[FileEntry] = []
    with os.scandir(folder) as found:
        for item in found:
            if (not hidden and item.name in HIDDEN_NAMES) or item.name.endswith(".harnass-save"):
                continue
            try:
                is_folder = item.is_dir()
            except OSError:
                is_folder = False
            entries.append(
                FileEntry(
                    name=item.name.encode("utf-8", "replace").decode(),
                    path=f"{shown}/{item.name}".lstrip("/").encode("utf-8", "replace").decode(),
                    folder=is_folder,
                    outside=item.is_symlink() and not is_within_workspace(Path(item.path), root),
                )
            )
    entries.sort(key=lambda e: (not e.folder, e.name.lower(), e.name))
    return FolderResponse(path=shown, entries=entries[:_MAX_ENTRIES], more=max(0, len(entries) - _MAX_ENTRIES))


def _count_files(folder: Path) -> int:
    count = 0
    for here, dirs, files in os.walk(folder, followlinks=False):
        count += len(files) + sum(os.path.islink(os.path.join(here, d)) for d in dirs)
        if count >= _MAX_COUNTED:
            break
    return count


def move_to_trash(path: Path) -> bool:
    """Put a file or folder into the trash of the system. False if there is none for it."""
    gio = shutil.which("gio")
    if not gio:
        return False
    try:
        done = subprocess.run([gio, "trash", "--", str(path)], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and not os.path.lexists(path)


def _delete(path: Path, body: DeleteRequest) -> None:
    mode = path.lstat().st_mode
    is_folder = stat.S_ISDIR(mode)
    if is_folder and _count_files(path) != body.files:
        raise HTTPException(409, "The folder has changed since you were asked. Nothing was deleted.")
    if not body.permanent:
        if move_to_trash(path):
            return
        # The page asks again, and says that this cannot be undone
        raise HTTPException(501, "There is no trash for this file.")
    if is_folder:
        shutil.rmtree(path)
    else:
        path.unlink()


def build_files_router(known_projects: Callable[[], Awaitable[list[str]]]) -> APIRouter:
    """Create the routes. What works on the disk runs beside the server, so that a chat never waits for it."""
    router = APIRouter(prefix="/files", tags=["files"])

    async def project(raw: str) -> Path:
        wanted = str(Path(raw).expanduser().resolve()) if raw else ""
        if wanted not in await known_projects():
            raise HTTPException(403, "This folder is not one of your projects.")
        if not Path(wanted).is_dir():
            raise HTTPException(404, "The folder of this project is not there any more.")
        return Path(wanted)

    @router.get("/folder", response_model=FolderResponse)
    async def folder(
        workspace_root: str = Query(...), path: str = Query(""), hidden: bool = Query(False)
    ) -> FolderResponse:
        root = await project(workspace_root)
        with _plain_errors():
            place = _inside(root, path, allow_root=True)
            return await asyncio.to_thread(_list, root, place, path.strip("/"), hidden)

    @router.get("/read", response_model=FileResponseModel)
    async def read(workspace_root: str = Query(...), path: str = Query(...)) -> FileResponseModel:
        root = await project(workspace_root)
        with _plain_errors():
            return await asyncio.to_thread(_read, _inside(root, path), path)

    @router.get("/raw")
    async def raw(workspace_root: str = Query(...), path: str = Query(...)) -> Response:
        """The bytes of a picture."""
        root = await project(workspace_root)
        with _plain_errors():
            place = _inside(root, path)
            if _regular_file(place).st_size > _MAX_IMAGE_BYTES:
                raise HTTPException(413, "This picture is too large to show.")
            data = await asyncio.to_thread(place.read_bytes)
        mime = _image_type(data[:16])
        if mime is None:
            raise HTTPException(400, "This is not a picture.")
        return Response(data, media_type=mime)

    @router.post("/versions", response_model=VersionsResponse)
    async def versions(body: VersionsRequest) -> VersionsResponse:
        root = await project(body.workspace_root)

        def look() -> dict[str, str | None]:
            found: dict[str, str | None] = {}
            for path in body.paths[:100]:
                try:
                    found[path] = _disk_version(_inside(root, path))
                except (OSError, HTTPException):
                    found[path] = None
            return found

        return VersionsResponse(versions=await asyncio.to_thread(look))

    @router.put("/save", response_model=SaveResponse)
    async def save(body: SaveRequest) -> SaveResponse:
        root = await project(body.workspace_root)
        with _plain_errors():
            # A link that stays in the project stays a link: its target gets the text
            return await asyncio.to_thread(_save, _inside(root, body.path).resolve(), body)

    @router.post("/new", response_model=FileEntry)
    async def new(body: NewRequest) -> FileEntry:
        root = await project(body.workspace_root)
        with _plain_errors():
            place = _inside(root, body.path)
            if os.path.lexists(place):
                raise FileExistsError
            place.parent.mkdir(parents=True, exist_ok=True)
            if body.folder:
                place.mkdir()
            else:
                place.open("xb").close()
        return FileEntry(name=place.name, path=body.path.strip("/"), folder=body.folder)

    @router.post("/rename", response_model=FileEntry)
    async def rename(body: RenameRequest) -> FileEntry:
        root = await project(body.workspace_root)
        with _plain_errors():
            old, new_place = _inside(root, body.path), _inside(root, body.new_path)
            old.lstat()
            if os.path.lexists(new_place):
                raise FileExistsError
            old.rename(new_place)
        return FileEntry(name=new_place.name, path=body.new_path.strip("/"), folder=new_place.is_dir())

    @router.post("/delete-info", response_model=DeleteInfoResponse)
    async def delete_info(body: PathRequest) -> DeleteInfoResponse:
        root = await project(body.workspace_root)
        with _plain_errors():
            place = _inside(root, body.path)
            is_folder = stat.S_ISDIR(place.lstat().st_mode)
            files = await asyncio.to_thread(_count_files, place) if is_folder else 0
            return DeleteInfoResponse(folder=is_folder, files=files)

    @router.post("/delete", status_code=204)
    async def delete(body: DeleteRequest) -> None:
        root = await project(body.workspace_root)
        with _plain_errors():
            await asyncio.to_thread(_delete, _inside(root, body.path), body)

    return router
