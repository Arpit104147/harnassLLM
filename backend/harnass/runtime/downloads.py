"""Download models in the background, with pause, continue after a restart, and a check of every file."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, BinaryIO, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from harnass.in_place import delete, put_in_place
from harnass.runtime.hub import HubClient, HubError, HubGone, explain_refusal, safe_file_name


# Room that a download leaves for everything else on the computer
RESERVE_BYTES = 3_000_000_000
_ALMOST_FULL_BYTES = 500_000_000
_BLOCK = 256 * 1024
_RECHECK_BLOCK = 128 * _BLOCK
_DISK_CHECK_EVERY = 256 * _BLOCK
_WAITS_S = (1.0, 2.0, 5.0, 10.0, 20.0)
_METER_S = 12.0
_KEPT_FINISHED = 20
_CONTENT_RANGE_RE = re.compile(r"bytes (\d+)-\d+/(\d+)")


class DownloadError(RuntimeError):
    """The download cannot go on, with a reason for the user."""


class _FileChanged(DownloadError):
    """The server has another file than the one that was chosen."""


class DownloadFile(BaseModel):
    """One of the files a model consists of."""

    path: str  # on Hugging Face
    name: str  # on this computer
    size: int
    sha256: str
    done: bool = False
    # This download wrote it, so cancelling may delete it again
    ours: bool = False


class Download(BaseModel):
    """One model that is being downloaded, or was."""

    id: str
    repo: str
    revision: str
    option: str
    name: str
    label: str
    folder: str
    files: list[DownloadFile]
    state: Literal["running", "paused", "failed", "done"] = "paused"
    # What it is busy with, when that is not simply downloading
    note: str = ""
    error: str = ""
    size: int = 0
    received: int = 0
    speed: int = 0
    seconds_left: int | None = None
    # Its name in the library, once it is there
    model_id: str = ""
    # The server has other files by now, so look again before going on
    outdated: bool = False


def free_bytes(folder: Path) -> int:
    """Return the free space on the disk that holds a folder, even if the folder is not there yet."""
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def usable_folder(text: str) -> Path:
    """Return a folder that models can be saved in, or say why it cannot be used."""
    folder = Path(text.strip()).expanduser()
    if not folder.is_absolute():
        raise DownloadError("Write the whole path of the folder.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DownloadError(f"This folder cannot be made: {folder}") from exc
    if not os.access(folder, os.W_OK | os.X_OK):
        raise DownloadError(f"The app may not write into this folder: {folder}")
    return folder.resolve()


def _gigabytes(size: float) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e8 else f"{max(1, round(size / 1e6))} MB"


class _PartFile:
    """An unfinished file, with the checksum of what is in it so far. Used in threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.size = 0
        self._sum = hashlib.sha256()
        self._file: BinaryIO = path.open("a+b")
        self._file.seek(0)

    def take_in(self) -> bool:
        """Read the next piece of what an earlier try left behind. Returns whether there was one."""
        block = self._file.read(_RECHECK_BLOCK)
        self._sum.update(block)
        self.size += len(block)
        return bool(block)

    def write(self, block: bytes) -> None:
        self._file.write(block)
        self._sum.update(block)
        self.size += len(block)

    def start_over(self) -> None:
        self._file.truncate(0)
        self._sum = hashlib.sha256()
        self.size = 0

    def finish(self, sha256: str, target: Path) -> bool:
        """Give the file its real name if it is exactly the right one, or else delete it."""
        self._file.flush()
        right = self._sum.hexdigest() == sha256
        if right:
            os.fsync(self._file.fileno())
        self._file.close()  # Windows neither renames nor deletes a file that is still open
        if right:
            put_in_place(self.path, target)
        else:
            delete(self.path)
        return right

    def close(self) -> None:
        with contextlib.suppress(OSError):  # a full disk was already reported
            self._file.close()


async def _in_thread[T](work: Callable[..., T], *arguments: Any) -> T:
    """Work on a file without holding up the app. Even when cancelled, the work is never cut in half."""
    task = asyncio.ensure_future(asyncio.to_thread(work, *arguments))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise


class DownloadManager:
    """All downloads of models. They are remembered, so an unfinished one survives a restart."""

    def __init__(
        self,
        hub: HubClient,
        folder: Callable[[], Path],
        state_path: Path,
        on_done: Callable[[Path], Awaitable[str]],
    ) -> None:
        self._hub = hub
        self._folder = folder
        self._state_path = state_path
        self._on_done = on_done
        self._items = self._read()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._meters: dict[str, deque[tuple[float, int]]] = {}
        # Two versions of a model can share a vision file, which is only downloaded once
        self._locks: dict[Path, asyncio.Lock] = {}

    # ------------------------------------------------------------ what the interface asks for

    def items(self) -> list[Download]:
        """Return all downloads, the newest first, with their speed."""
        for item in self._items.values():
            meter = self._meters.get(item.id)
            item.speed, item.seconds_left = 0, None
            if item.state == "running" and meter and len(meter) > 1:
                (first, before), (last, now) = meter[0], meter[-1]
                item.speed = int((now - before) / max(last - first, 0.001))
                if item.speed:
                    item.seconds_left = round((item.size - item.received) / item.speed)
        return list(reversed(self._items.values()))

    async def start(self, repo: str, option: str) -> Download:
        """Start downloading one version of a model. Asking twice changes nothing."""
        if (known := self._find(repo, option)) and known.state != "done":
            return await self.resume(known.id)
        item = await self._plan(repo, option)
        if known := self._find(repo, option):
            if known.state != "done":  # a second click was faster
                return known
            del self._items[known.id]
        self._check_space(item)
        self._items[item.id] = item
        self._run(item)
        return item

    async def pause(self, download_id: str) -> Download:
        """Stop for now. Everything received so far is kept."""
        item = self._get(download_id)
        if item.state == "running":
            await self._stop(item)
        return item

    async def resume(self, download_id: str) -> Download:
        """Go on where a download stopped, or try again after a problem."""
        item = self._get(download_id)
        if item.state in ("paused", "failed"):
            if item.outdated:
                await self._look_again(item)
                if item.state == "running":
                    return item
            self._check_space(item)
            self._run(item)
        return item

    async def remove(self, download_id: str) -> None:
        """Forget a download. An unfinished one is cancelled, and what it wrote is deleted."""
        item = self._get(download_id)
        await self._stop(item)
        del self._items[item.id]
        if item.state != "done":
            wanted = self._wanted_paths(exclude=item)
            await _in_thread(self._delete_files, item, frozenset(), wanted)
        self._save()

    async def close(self) -> None:
        """Stop everything, so that it can go on the next time."""
        for item in self._items.values():
            await self._stop(item)

    # ------------------------------------------------------------ planning

    def _get(self, download_id: str) -> Download:
        item = self._items.get(download_id)
        if item is None:
            raise DownloadError("This download is no longer in the list.")
        return item

    def _find(self, repo: str, option: str) -> Download | None:
        return next((d for d in self._items.values() if (d.repo, d.option) == (repo, option)), None)

    async def _plan(self, repo: str, option_id: str, *, instead_of: Download | None = None) -> Download:
        """Work out which files are needed and where they go."""
        model = await self._hub.details(repo, fresh=instead_of is not None)
        if model.needs_account:
            raise DownloadError(
                "The maker of this model only gives it to people who sign in on Hugging Face and accept "
                "their terms. The app has no account there, so download it on the web page."
            )
        option = next((o for o in model.options if o.id == option_id), None)
        if option is None:
            raise DownloadError("This version is no longer on Hugging Face. Choose another one.")
        root = self._folder()
        folder = root / model.publisher / model.repo.partition("/")[2]
        # Only of the folder. While another download writes the file, Windows gives the place of the file in another spelling
        inside = folder.resolve().is_relative_to(root.resolve())
        files = []
        for file in [*option.files, *([option.vision] if option.vision else [])]:
            name = safe_file_name(file.path)
            if name is None or not inside or (folder / name).is_symlink():
                raise DownloadError("This model has a file name that is not safe, so it is not downloaded.")
            files.append(DownloadFile(path=file.path, name=name, size=file.size, sha256=file.sha256))
        item = Download(
            id=uuid.uuid4().hex[:12],
            repo=repo,
            revision=model.revision,
            option=option_id,
            name=model.name,
            label=option.label,
            folder=str(folder),
            files=files,
            size=sum(f.size for f in files),
        )
        if instead_of:
            self._delete_files(
                instead_of,
                keep={f.sha256 for f in files},
                wanted=self._wanted_paths(exclude=instead_of),
            )
        for file in files:
            file.done = _is_here(folder / file.name, file)
        if all(f.done for f in files):
            raise DownloadError(f"You already have this one. It is in {folder}.")
        item.received = _received(item)
        return item

    async def _look_again(self, item: Download) -> None:
        """The server has other files now, so go on with those. What did not change is kept."""
        ours = {f.sha256 for f in item.files if f.ours}
        fresh = await self._plan(item.repo, item.option, instead_of=item)
        for file in fresh.files:
            file.ours = file.done and file.sha256 in ours
        item.revision, item.files, item.size = fresh.revision, fresh.files, fresh.size
        item.received, item.outdated = fresh.received, False
        self._save()

    def _check_space(self, item: Download) -> None:
        """Refuse a download that would fill the disk, before it starts."""
        waiting = sum(d.size - d.received for d in self._items.values() if d.state == "running" and d is not item)
        missing = item.size - item.received
        try:
            free = free_bytes(Path(item.folder))
        except OSError as exc:
            raise DownloadError(f"The folder for models cannot be read: {item.folder}") from exc
        if missing + waiting + RESERVE_BYTES > free:
            others = f", other downloads still need {_gigabytes(waiting)}" if waiting else ""
            raise DownloadError(
                f"This needs {_gigabytes(missing)}, but only {_gigabytes(free)} are free on the disk{others}, and "
                f"{_gigabytes(RESERVE_BYTES)} stay free for the rest of the computer. "
                "Delete something you no longer need, or choose a smaller version."
            )

    # ------------------------------------------------------------ downloading

    def _run(self, item: Download) -> None:
        item.state, item.error, item.note = "running", "", ""
        self._meters[item.id] = deque()
        self._tasks[item.id] = asyncio.create_task(self._work(item))
        self._save()

    async def _stop(self, item: Download) -> None:
        task = self._tasks.pop(item.id, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task})
        if item.state == "running":  # it may have finished in the last moment
            item.state, item.note = "paused", ""
            self._save()

    async def _work(self, item: Download) -> None:
        try:
            for file in item.files:
                if not file.done:
                    await self._fetch(item, file)
                    self._save()
            with contextlib.suppress(OSError):  # it is complete, even if the library cannot be read now
                item.model_id = await self._on_done(Path(item.folder) / item.files[0].name)
            item.state, item.note, item.received = "done", "", item.size
            self._save()
            return
        except (DownloadError, HubError) as exc:
            item.outdated |= isinstance(exc, (_FileChanged, HubGone))
            problem = str(exc)
        except OSError as exc:
            problem = (
                "The disk is full. Free some space, then try again. What is already here is kept."
                if exc.errno in (errno.ENOSPC, errno.EDQUOT)
                else f"The file cannot be saved in {item.folder}: {exc.strerror or exc}"
            )
        item.state, item.note, item.error, item.received = "failed", "", problem, _received(item)
        self._save()

    async def _fetch(self, item: Download, file: DownloadFile) -> None:
        """Download one file, check it, and only then give it its real name."""
        target = Path(item.folder) / file.name
        lock = self._locks.setdefault(target, asyncio.Lock())
        if lock.locked():
            item.note = "Waiting for a file that another download is getting"
        async with lock:
            if _is_here(target, file):
                file.done = True
                item.received = _received(item)
                return
            await _in_thread(lambda: target.parent.mkdir(parents=True, exist_ok=True))
            part = await _in_thread(_PartFile, _part_path(item, file))
            try:
                item.note = "Checking what is already here" if part.path.stat().st_size else ""
                while await _in_thread(part.take_in):
                    pass
                item.note = ""
                await self._receive(item, file, part)
                item.note = "Checking the file"
                if not await _in_thread(part.finish, file.sha256, target):
                    raise DownloadError("The download is damaged, so it was deleted. Try again.")
            finally:
                await _in_thread(part.close)
            file.done = file.ours = True
            item.note, item.received = "", _received(item)

    async def _receive(self, item: Download, file: DownloadFile, part: _PartFile) -> None:
        """Get the rest of a file, and go on by itself when the connection breaks."""
        failures = 0
        while part.size != file.size:
            if part.size > file.size:
                await _in_thread(part.start_over)
            before = part.size
            try:
                await self._stream(item, file, part)
            except httpx.HTTPError as exc:
                failures = 1 if part.size - before >= _BLOCK else failures + 1
                if failures > len(_WAITS_S):
                    raise DownloadError(
                        "The connection was lost. What is already here is kept, so you can go on later."
                    ) from exc
                item.note = "The connection was lost. Trying again"
                self._meters[item.id].clear()
                await asyncio.sleep(_WAITS_S[failures - 1])

    async def _stream(self, item: Download, file: DownloadFile, part: _PartFile) -> None:
        headers = {"Accept-Encoding": "identity"}
        if part.size:
            headers["Range"] = f"bytes={part.size}-"
        address = f"/{item.repo}/resolve/{item.revision}/{quote(file.path)}"
        async with self._hub.http.stream("GET", address, headers=headers) as response:
            if response.status_code == 429 or response.status_code >= 500:
                response.raise_for_status()  # often gone after a moment
            if response.status_code == 416:
                raise _FileChanged("The file was changed on Hugging Face. Try again to get the new one.")
            explain_refusal(response)
            place = _CONTENT_RANGE_RE.fullmatch(response.headers.get("content-range", ""))
            if part.size and (response.status_code != 206 or place is None or int(place[1]) != part.size):
                await _in_thread(part.start_over)  # this server cannot go on in the middle
                if response.status_code == 206:
                    raise httpx.RemoteProtocolError("The server sent another part of the file.")
            total = place[2] if place else response.headers.get("content-length", file.size)
            promised = [r.headers.get("x-linked-etag", "").strip('"') for r in response.history]
            try:
                total_int = int(total)
            except (TypeError, ValueError) as exc:
                raise _FileChanged("The server reported an invalid file size. Try again.") from exc
            if total_int != file.size or any(p and p != file.sha256 for p in promised):
                raise _FileChanged("The file was changed on Hugging Face. Try again to get the new one.")

            item.note = ""
            done_before = sum(f.size for f in item.files if f.done)
            next_look = part.size
            async for block in response.aiter_bytes(_BLOCK):
                if part.size + len(block) > file.size:
                    raise _FileChanged("The file is larger than it should be. Try again.")
                if part.size >= next_look:
                    next_look = part.size + _DISK_CHECK_EVERY
                    if free_bytes(part.path.parent) < _ALMOST_FULL_BYTES:
                        raise DownloadError("The disk is almost full, so the download stopped. Free some space first.")
                await _in_thread(part.write, block)
                item.received = done_before + part.size
                self._measure(item)
        if part.size < file.size:
            raise httpx.RemoteProtocolError("The file ended too early.")

    def _measure(self, item: Download) -> None:
        """Remember how much was there at which time, for the last few seconds."""
        meter, now = self._meters[item.id], time.monotonic()
        if meter and now - meter[-1][0] < 0.2:
            return
        meter.append((now, item.received))
        while now - meter[0][0] > _METER_S:
            meter.popleft()

    def _wanted_paths(self, *, exclude: Download) -> set[Path]:
        return {
            Path(d.folder) / f.name
            for d in list(self._items.values())
            if d is not exclude
            for f in d.files
        }

    def _delete_files(
        self,
        item: Download,
        keep: frozenset[str] | set[str] = frozenset(),
        wanted: set[Path] | None = None,
    ) -> None:
        """Delete what an unfinished download wrote, and nothing else."""
        folder = Path(item.folder)
        in_use = self._wanted_paths(exclude=item) if wanted is None else wanted
        for file in item.files:
            if folder / file.name in in_use or file.sha256 in keep:
                continue
            _part_path(item, file).unlink(missing_ok=True)
            if file.done and file.ours:
                (folder / file.name).unlink(missing_ok=True)
        for empty in (folder, folder.parent):
            with contextlib.suppress(OSError):  # not empty, or already gone
                empty.rmdir()

    # ------------------------------------------------------------ remembering

    def _read(self) -> dict[str, Download]:
        try:
            saved = [Download.model_validate(d) for d in json.loads(self._state_path.read_text(encoding="utf-8"))]
        except (OSError, ValueError, TypeError, ValidationError):
            return {}
        for item in saved:
            if item.state == "running":  # the app was closed in the middle of it
                item.state = "paused"
            if item.state != "done":
                item.received = _received(item)
        return {item.id: item for item in saved}

    def _save(self) -> None:
        finished = [d.id for d in self._items.values() if d.state == "done"]
        for old in finished[:-_KEPT_FINISHED]:
            del self._items[old]
        volatile = {"note", "speed", "seconds_left"}
        data = [d.model_dump(mode="json", exclude=volatile) for d in self._items.values()]
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        draft = self._state_path.with_suffix(".tmp")
        draft.write_text(json.dumps(data, indent=1), encoding="utf-8")
        put_in_place(draft, self._state_path)


def _part_path(item: Download, file: DownloadFile) -> Path:
    """An unfinished file carries the start of its checksum, so it is never mixed with another version."""
    return Path(item.folder) / f"{file.name}.{file.sha256[:8]}.part"


def _is_here(target: Path, file: DownloadFile) -> bool:
    """Return whether a file is already there. A different one is never replaced."""
    if not target.exists():
        return False
    if target.stat().st_size != file.size:
        raise DownloadError(f"There is already another file with this name. Move or delete it first: {target}")
    return True


def _received(item: Download) -> int:
    size = 0
    for file in item.files:
        with contextlib.suppress(OSError):
            size += file.size if file.done else min(file.size, _part_path(item, file).stat().st_size)
    return size
