"""Reads the text of PDF, Word and LibreOffice files.

A file from outside may be broken or made to fill the computer. So it is read in a process of its
own, with limits for time and memory. Nothing in a file is run and no link in it is opened.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree


NAME = "read-document"

MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 2_000
_MAX_UNPACKED = 200 * 1024 * 1024
_MAX_XML = 40 * 1024 * 1024
_MAX_CHARS = 8_000_000
_MAX_MEMORY = 1024 * 1024 * 1024
TIME_LIMIT = 60.0

LOCKED = "This file is locked with a password. Save a copy without the password and attach that."
# The newer kind of protection needs a package that the app does not have
PROTECTED = "This file is protected in a way the app cannot open. Print it to a new PDF and attach that."
SCANNED = "This file holds no text, only pictures of pages (a scan), so it cannot be read here."
BROKEN = "This file is damaged and cannot be read."
TOO_SLOW = "This file takes too long to read."
TOO_LARGE = "This file is too large to read."
TOO_MANY_PAGES = f"This file has more than {MAX_PAGES:,} pages."
OLD_WORD = "Old Word files (.doc) cannot be read here. Save it as .docx or PDF."
NO_WORDS = "This file holds no text."

_OLE = b"\xd0\xcf\x11\xe0"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_ODF_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"


class DocumentProblem(Exception):
    """Why a file cannot be read, as one plain sentence for the user."""


def kind_of(raw: bytes, name: str) -> str | None:
    """Return "pdf", "docx" or "odt" for a document, from its content, or None for other files."""
    if raw.startswith(b"%PDF"):
        return "pdf"
    suffix = Path(name).suffix.lower()
    if raw.startswith(_OLE) and suffix in (".doc", ".docx"):
        return "docx"  # reading it says why it does not work
    if not raw.startswith(b"PK"):
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as packed:
            names = set(packed.namelist())
    except (zipfile.BadZipFile, ValueError, OSError):
        return suffix[1:] if suffix in (".docx", ".odt") else None
    if "word/document.xml" in names:
        return "docx"
    if "content.xml" in names and suffix == ".odt":
        return "odt"
    return suffix[1:] if suffix in (".docx", ".odt") else None


def command(path: Path, kind: str) -> list[str]:
    """Return the command line that reads the file."""
    # An installed app has no separate Python, so its one program does this job too
    program = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "harnass"]
    return [*program, NAME, kind, str(path)]


async def read(path: Path, kind: str) -> dict[str, Any]:
    """Return `{"unit", "pages", "headings", "blocks": [[place, text]]}` of a document."""
    process = await asyncio.create_subprocess_exec(
        *command(path, kind),
        cwd="/",  # so that no file of the current folder is taken for a part of the app
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), TIME_LIMIT)
    except asyncio.TimeoutError:
        raise DocumentProblem(TOO_SLOW) from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    try:
        answer = json.loads(out)
    except ValueError:
        # It ended without an answer: stopped by the limit of memory, or it crashed
        raise DocumentProblem(TOO_LARGE if process.returncode != 1 else BROKEN) from None
    if "problem" in answer:
        raise DocumentProblem(answer["problem"])
    return answer


# ---------------------------------------------------------------- in the reading process


def main(arguments: list[str]) -> int:
    """Read one file as `command` asks for it and print what `read` returns."""
    import resource

    kind, path = arguments
    seconds = int(TIME_LIMIT) + 5
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_AS, (_MAX_MEMORY, _MAX_MEMORY))
    try:
        answer = _read_here(Path(path).read_bytes(), kind, path)
    except DocumentProblem as problem:
        answer = {"problem": str(problem)}
    except MemoryError:
        answer = {"problem": TOO_LARGE}
    except Exception:  # a broken file can fail anywhere
        answer = {"problem": BROKEN}
    sys.stdout.write(json.dumps(answer))
    return 0


def _read_here(raw: bytes, kind: str, name: str) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise DocumentProblem(TOO_LARGE)
    if kind == "pdf":
        return _read_pdf(raw)
    if raw.startswith(_OLE):
        raise DocumentProblem(OLD_WORD if name.lower().endswith(".doc") else LOCKED)
    with zipfile.ZipFile(io.BytesIO(raw)) as packed:
        if sum(item.file_size for item in packed.infolist()) > _MAX_UNPACKED:
            raise DocumentProblem(TOO_LARGE)
        lines = _docx_lines(packed) if kind == "docx" else _odt_lines(packed)
    return _by_sections(lines)


def _read_pdf(raw: bytes) -> dict[str, Any]:
    from pypdf import PdfReader
    from pypdf.errors import DependencyError

    reader = PdfReader(io.BytesIO(raw))
    try:
        # Many files are only protected against changes and open without a password
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentProblem(LOCKED)
    except DependencyError:
        raise DocumentProblem(PROTECTED) from None
    if len(reader.pages) > MAX_PAGES:
        raise DocumentProblem(TOO_MANY_PAGES)
    blocks: list[list[str]] = []
    total = 0
    for number, page in enumerate(reader.pages, 1):
        text = _clean(page.extract_text() or "")
        total += len(text)
        if total > _MAX_CHARS:
            raise DocumentProblem(TOO_LARGE)
        blocks.append([str(number), text])
    # A scan may carry a page number or a stamp as text
    if sum(len(text.split()) for _, text in blocks) < 3 * len(blocks):
        raise DocumentProblem(SCANNED if _has_pictures(reader) else NO_WORDS)
    return {
        "unit": "page",
        "pages": len(blocks),
        "headings": _outline(reader) or _first_lines(blocks),
        "blocks": blocks,
    }


def _has_pictures(reader: Any) -> bool:
    for page in reader.pages[:5]:
        resources = page.get("/Resources")
        found = resources.get_object().get("/XObject") if resources else None
        if found and any(x.get_object().get("/Subtype") == "/Image" for x in found.get_object().values()):
            return True
    return False


def _outline(reader: Any) -> list[str]:
    """Return the titles of the bookmarks of a PDF."""
    found: list[str] = []

    def _walk(items: list[Any], depth: int) -> None:
        for item in items:
            if len(found) >= 60:
                return
            if isinstance(item, list):
                if depth < 2:
                    _walk(item, depth + 1)
            elif title := " ".join(str(item.title or "").split()):
                found.append(title[:80])

    try:
        _walk(reader.outline, 0)
    except Exception:  # bookmarks are only a help
        return []
    return found


def _first_lines(blocks: list[list[str]]) -> list[str]:
    """Return the short first lines of the pages, which are mostly headings."""
    found: list[str] = []
    for _, text in blocks:
        line = text.split("\n", 1)[0].strip()
        if 3 < len(line) <= 60 and line[-1] not in ".,;:" and any(c.isalpha() for c in line):
            found.append(line)
    return list(dict.fromkeys(found))[:60]


def _clean(text: str) -> str:
    text = text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def _xml(packed: zipfile.ZipFile, name: str) -> ElementTree.Element:
    with packed.open(name) as part:
        data = part.read(_MAX_XML + 1)
    if len(data) > _MAX_XML:
        raise DocumentProblem(TOO_LARGE)
    # Office files never have these, and they can blow up a small file
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise DocumentProblem(BROKEN)
    return ElementTree.fromstring(data)


def _docx_text(element: ElementTree.Element) -> str:
    pieces = []
    for node in element.iter():
        if node.tag == f"{_W}t":
            pieces.append(node.text or "")
        elif node.tag == f"{_W}tab":
            pieces.append("\t")
        elif node.tag in (f"{_W}br", f"{_W}cr"):
            pieces.append("\n")
    return "".join(pieces)


def _docx_lines(packed: zipfile.ZipFile) -> list[tuple[bool, str]]:
    """Return `(is a heading, line)` of a Word file."""
    headings: set[str] = set()
    if "word/styles.xml" in packed.namelist():
        for style in _xml(packed, "word/styles.xml").iter(f"{_W}style"):
            name = style.find(f"{_W}name")
            # Word keeps the English names also where the program speaks another language
            label = (name.get(f"{_W}val", "") if name is not None else "").lower()
            if label.startswith("heading") or label == "title" or style.find(f"{_W}pPr/{_W}outlineLvl") is not None:
                headings.add(style.get(f"{_W}styleId", ""))
    lines: list[tuple[bool, str]] = []

    def _walk(element: ElementTree.Element) -> None:
        for child in element:
            if child.tag == f"{_W}p":
                style = child.find(f"{_W}pPr/{_W}pStyle")
                heading = style is not None and style.get(f"{_W}val") in headings
                text = _docx_text(child).strip()
                if text and not heading and child.find(f"{_W}pPr/{_W}numPr") is not None:
                    text = f"- {text}"
                if text:
                    lines.append((heading, text))
            elif child.tag == f"{_W}tr":
                cells = [" ".join(_docx_text(c).split()) for c in child.findall(f"{_W}tc")]
                if any(cells):
                    lines.append((False, " | ".join(cells)))
            else:
                _walk(child)

    body = _xml(packed, "word/document.xml").find(f"{_W}body")
    if body is None:
        raise DocumentProblem(BROKEN)
    _walk(body)
    return lines


def _odt_text(element: ElementTree.Element) -> str:
    pieces = [element.text or ""]
    for child in element:
        if child.tag == f"{_ODF_TEXT}s":
            pieces.append(" " * min(int(child.get(f"{_ODF_TEXT}c", "1")), 80))
        elif child.tag == f"{_ODF_TEXT}tab":
            pieces.append("\t")
        elif child.tag == f"{_ODF_TEXT}line-break":
            pieces.append("\n")
        elif child.tag != f"{_ODF_TEXT}note":
            pieces.append(_odt_text(child))
        pieces.append(child.tail or "")
    return "".join(pieces)


def _odt_lines(packed: zipfile.ZipFile) -> list[tuple[bool, str]]:
    """Return `(is a heading, line)` of a LibreOffice text."""
    if "META-INF/manifest.xml" in packed.namelist():
        with packed.open("META-INF/manifest.xml") as part:
            if b"encryption-data" in part.read(_MAX_XML):
                raise DocumentProblem(LOCKED)
    lines: list[tuple[bool, str]] = []

    def _walk(element: ElementTree.Element, in_list: bool) -> None:
        for child in element:
            if child.tag in (f"{_ODF_TEXT}h", f"{_ODF_TEXT}p"):
                if text := _odt_text(child).strip():
                    heading = child.tag == f"{_ODF_TEXT}h"
                    lines.append((heading, f"- {text}" if in_list and not heading else text))
            elif child.tag == f"{_ODF_TABLE}table-row":
                cells = [" ".join(" ".join(c.itertext()).split()) for c in child.findall(f"{_ODF_TABLE}table-cell")]
                if any(cells):
                    lines.append((False, " | ".join(cells)))
            elif child.tag != f"{_ODF_TEXT}tracked-changes":
                _walk(child, in_list or child.tag == f"{_ODF_TEXT}list")

    _walk(_xml(packed, "content.xml"), False)
    return lines


def _by_sections(lines: list[tuple[bool, str]]) -> dict[str, Any]:
    """Group the lines of a Word or LibreOffice file under their headings."""
    blocks: list[list[str]] = []
    headings: list[str] = []
    total = 0
    for heading, line in lines:
        total += len(line)
        if total > _MAX_CHARS:
            raise DocumentProblem(TOO_LARGE)
        if heading:
            title = " ".join(line.split())[:80]
            headings.append(title)
            blocks.append([title, line])
        elif blocks:
            blocks[-1][1] += f"\n{line}"
        else:
            blocks.append(["", line])
    if not blocks:
        raise DocumentProblem(NO_WORDS)
    return {"unit": "section", "pages": 0, "headings": headings[:60], "blocks": blocks}
