"""Reads the text of PDF, Word and LibreOffice files.

A file from outside may be broken or made to fill the computer. So it is read in a process of its
own, with limits for time and memory. Nothing in a file is run and no link in it is opened.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from harnass.letters import whole


NAME = "read-document"

MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 2_000
MAX_OCR_PAGES = 50
_MAX_UNPACKED = 200 * 1024 * 1024
_MAX_XML = 40 * 1024 * 1024
_MAX_CHARS = 8_000_000
_MAX_MEMORY = 1536 * 1024 * 1024
TIME_LIMIT = 60.0
OCR_TIME_LIMIT = 300.0
_OCR_CPU_SECONDS = 300

LOCKED = "This file is locked with a password. Save a copy without the password and attach that."
# The newer kind of protection needs a package that the app does not have
PROTECTED = "This file is protected in a way the app cannot open. Print it to a new PDF and attach that."
SCANNED = "This PDF is a scan. Install Tesseract to read it offline: sudo apt install tesseract-ocr poppler-utils"
TOO_MANY_OCR_PAGES = f"This scanned PDF has more than {MAX_OCR_PAGES} pages to read with OCR. Split it into smaller parts."
BROKEN = "This file is damaged and cannot be read."
TOO_SLOW = "This file takes too long to read."
TOO_LARGE = "This file is too large to read."
TOO_MANY_PAGES = f"This file has more than {MAX_PAGES:,} pages."
OLD_WORD = "Old Word files (.doc) cannot be read here. Save it as .docx or PDF."
NO_WORDS = "This file holds no text."

_OLE = b"\xd0\xcf\x11\xe0"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_ODF_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_XLSX_CHUNK_ROWS = 100
_XLSX_MAX_ROWS_PER_SHEET = 5_000
_XLSX_MAX_COLS = 100


class DocumentProblem(Exception):
    """Why a file cannot be read, as one plain sentence for the user."""


def kind_of(raw: bytes, name: str) -> str | None:
    """Return "pdf", "docx", "odt" or "xlsx" for a document, from its content, or None."""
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
        return suffix[1:] if suffix in (".docx", ".odt", ".xlsx") else None
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    if "content.xml" in names and suffix == ".odt":
        return "odt"
    return suffix[1:] if suffix in (".docx", ".odt", ".xlsx") else None


def command(path: Path, kind: str) -> list[str]:
    """Return the command line that reads the file."""
    # An installed app has no separate Python, so its one program does this job too
    program = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "harnass"]
    return [*program, NAME, kind, str(path)]


async def read(path: Path, kind: str) -> dict[str, Any]:
    """Return `{"unit", "pages", "headings", "blocks": [[place, text]]}` of a document."""
    process = await asyncio.create_subprocess_exec(
        *command(path, kind),
        cwd=tempfile.gettempdir() if sys.platform == "win32" else "/",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    limit = OCR_TIME_LIMIT if kind == "pdf" and TIME_LIMIT >= 60.0 else TIME_LIMIT
    try:
        out, _ = await asyncio.wait_for(process.communicate(), limit)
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
    kind, path = arguments
    if sys.platform != "win32":
        import resource

        seconds = (max(int(TIME_LIMIT), _OCR_CPU_SECONDS) if kind == "pdf" else int(TIME_LIMIT)) + 5
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
        try:
            resource.setrlimit(resource.RLIMIT_AS, (_MAX_MEMORY, _MAX_MEMORY))
        except (ValueError, OSError):
            pass  # macOS does not always permit lowering RLIMIT_AS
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
        if kind == "xlsx":
            return _read_xlsx(packed)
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
    scanned_pages: list[int] = []
    total = 0
    for number, page in enumerate(reader.pages, 1):
        text = _clean(page.extract_text() or "")
        if len(text.split()) < 3 and _page_has_pictures(page):
            scanned_pages.append(number)
        total += len(text)
        if total > _MAX_CHARS:
            raise DocumentProblem(TOO_LARGE)
        blocks.append([str(number), text])

    ocr_backend = ""
    ocr_pages = 0
    if scanned_pages:
        tesseract = shutil.which("tesseract")
        if tesseract:
            if len(scanned_pages) > MAX_OCR_PAGES:
                raise DocumentProblem(TOO_MANY_OCR_PAGES)
            ocr_texts = _ocr_pdf_pages(raw, reader, scanned_pages, tesseract)
            for number, ocr_text in ocr_texts.items():
                if not ocr_text:
                    continue
                prev = blocks[number - 1][1]
                combined = _clean(f"{prev}\n{ocr_text}" if prev else ocr_text)
                total += max(0, len(combined) - len(prev))
                if total > _MAX_CHARS:
                    raise DocumentProblem(TOO_LARGE)
                blocks[number - 1][1] = combined
                ocr_pages += 1
            if ocr_pages:
                ocr_backend = "tesseract"

    # A scan may carry a page number or a stamp as text
    if sum(len(text.split()) for _, text in blocks) < 3 * len(blocks) and ocr_pages == 0:
        if sys.platform == "darwin":
            scanned_msg = "This PDF is a scan. Install Tesseract to read it offline: brew install tesseract poppler"
        elif sys.platform == "win32":
            scanned_msg = (
                "This PDF is a scan. Install Tesseract to read it offline: "
                "winget install UB-Mannheim.TesseractOCR"
            )
        else:
            scanned_msg = SCANNED
        raise DocumentProblem(scanned_msg if scanned_pages or _has_pictures(reader) else NO_WORDS)
    result: dict[str, Any] = {
        "unit": "page",
        "pages": len(blocks),
        "headings": _outline(reader) or _first_lines(blocks),
        "blocks": blocks,
    }
    if ocr_backend:
        result["ocr"] = ocr_backend
        result["ocr_pages"] = ocr_pages
    return result


def _page_has_pictures(page: Any) -> bool:
    try:
        resources = page.get("/Resources")
        found = resources.get_object().get("/XObject") if resources else None
        return bool(
            found and any(x.get_object().get("/Subtype") == "/Image" for x in found.get_object().values())
        )
    except Exception:
        return False


def _has_pictures(reader: Any) -> bool:
    return any(_page_has_pictures(page) for page in reader.pages[:5])


def _ocr_image_file(image_path: Path, tesseract: str) -> str:
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        completed = subprocess.run(
            [tesseract, str(image_path), "stdout", "--psm", "3", "-l", "eng"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return _clean(completed.stdout.decode("utf-8", "replace"))


def _ocr_pdf_pages(raw: bytes, reader: Any, page_numbers: list[int], tesseract: str) -> dict[int, str]:
    """Run local Tesseract OCR on the given 1-indexed PDF pages (no cloud or vision fallback)."""
    pdftoppm = shutil.which("pdftoppm")
    out: dict[int, str] = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        pdf_path = tmp_dir / "input.pdf"
        if pdftoppm:
            pdf_path.write_bytes(raw)
        for number in page_numbers:
            if pdftoppm:
                prefix = tmp_dir / f"p{number}"
                try:
                    rendered = subprocess.run(
                        [
                            pdftoppm,
                            "-r",
                            "200",
                            "-gray",
                            "-png",
                            "-f",
                            str(number),
                            "-l",
                            str(number),
                            "-singlefile",
                            str(pdf_path),
                            str(prefix),
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=60,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    rendered = None
                png_path = Path(f"{prefix}.png")
                if rendered is not None and rendered.returncode == 0 and png_path.is_file():
                    text = _ocr_image_file(png_path, tesseract)
                    png_path.unlink(missing_ok=True)
                    if text:
                        out[number] = text
                    continue
            # Fallback when pdftoppm is absent or rendering failed: extract embedded images via pypdf
            page = reader.pages[number - 1]
            parts: list[str] = []
            try:
                images = list(getattr(page, "images", ()))
            except Exception:
                images = []
            for idx, img in enumerate(images):
                suffix = Path(getattr(img, "name", "") or "img.png").suffix or ".png"
                img_path = tmp_dir / f"p{number}_{idx}{suffix}"
                try:
                    img_path.write_bytes(img.data)
                    piece = _ocr_image_file(img_path, tesseract)
                    if piece:
                        parts.append(piece)
                except Exception:
                    continue
                finally:
                    img_path.unlink(missing_ok=True)
            if parts:
                out[number] = "\n\n".join(parts)
    return out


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
    text = whole(text.replace("\x00", ""))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def _xml(packed: zipfile.ZipFile, name: str) -> ElementTree.Element:
    with packed.open(name) as part:
        data = part.read(_MAX_XML + 1)
    if len(data) > _MAX_XML:
        raise DocumentProblem(TOO_LARGE)
    # Office files never have these, and they can blow up a small file (also handle UTF-16 BOM/null bytes)
    flat = data.replace(b"\x00", b"")
    if b"<!DOCTYPE" in flat or b"<!ENTITY" in flat:
        raise DocumentProblem(BROKEN)
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        decoded = data.decode("utf-16", "ignore")
        if "<!DOCTYPE" in decoded or "<!ENTITY" in decoded:
            raise DocumentProblem(BROKEN)
    return ElementTree.fromstring(data)


def _docx_text(element: ElementTree.Element) -> str:
    if element.tag == f"{_M}oMath":
        return f" {_formula(element).strip()} "
    if element.tag == f"{_W}t":
        return element.text or ""
    if element.tag == f"{_W}tab":
        return "\t"
    if element.tag in (f"{_W}br", f"{_W}cr"):
        return "\n"
    return "".join(map(_docx_text, element))


def _formula(node: ElementTree.Element) -> str:
    """Write a formula of Word in one line, such as `(a+b)/2 = x^2`."""

    def inside(element: ElementTree.Element) -> str:
        return "".join(map(_formula, element))

    def part(name: str) -> str:
        found = node.find(f"{_M}{name}")
        return "" if found is None else inside(found)

    def tight(text: str) -> str:
        return text if len(text) < 2 or text.isalnum() else f"({text})"

    def sign(name: str, otherwise: str) -> str:
        found = node.find(f"{node.tag}Pr/{_M}{name}")
        return otherwise if found is None else found.get(f"{_M}val", "")

    kind = node.tag.removeprefix(_M)
    if kind == "t":
        return node.text or ""
    if kind == "f":
        return f"{tight(part('num'))}/{tight(part('den'))}"
    if kind in ("sSup", "sSub", "sSubSup", "nary", "limLow", "limUpp"):
        base = sign("chr", "∫") if kind == "nary" else part("e")
        low = part("lim" if kind == "limLow" else "sub")
        high = part("lim" if kind == "limUpp" else "sup")
        what = f" {part('e')}" if kind == "nary" else ""
        return base + (f"_{tight(low)}" if low else "") + (f"^{tight(high)}" if high else "") + what
    if kind == "rad":
        degree = part("deg")
        return f"√{f'[{degree}]' if degree else ''}({part('e')})"
    if kind == "d":
        return sign("begChr", "(") + ", ".join(map(inside, node.findall(f"{_M}e"))) + sign("endChr", ")")
    if kind == "m":
        return "; ".join(", ".join(map(inside, row.findall(f"{_M}e"))) for row in node.findall(f"{_M}mr"))
    if kind == "func":
        return f"{part('fName')} {part('e')}"
    return "" if kind.endswith("Pr") else inside(node)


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


def _col_index(cell_ref: str) -> int:
    """Convert an Excel cell reference like `AB12` into a 0-based column index."""
    idx = 0
    for ch in cell_ref:
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - 64)
        elif "a" <= ch <= "z":
            idx = idx * 26 + (ord(ch) - 96)
        else:
            break
    return max(0, idx - 1)


def _day_styles(packed: zipfile.ZipFile, names: set[str]) -> set[str]:
    """Which styles of cells show a day or a time. Excel saves those as a number of days."""
    if "xl/styles.xml" not in names:
        return set()
    root = _xml(packed, "xl/styles.xml")
    days = {*range(14, 23), 45, 47}
    for own in root.iter(f"{_S}numFmt"):
        code = own.get("formatCode", "")
        shown = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code)
        # How long something took, such as [h]:mm, is a plain number
        if re.search(r"[ymdhs]", shown, re.I) and "General" not in shown and not re.search(r"\[[hms]+\]", code, re.I):
            days.add(int(own.get("numFmtId", "0")))
    formats = root.find(f"{_S}cellXfs")
    return {str(at) for at, xf in enumerate(formats if formats is not None else ()) if int(xf.get("numFmtId", "0")) in days}


def _as_day(raw: str, first_day: datetime) -> str:
    try:
        moment = first_day + timedelta(days=float(raw), milliseconds=500)
    except (ValueError, OverflowError):
        return raw
    moment = moment.replace(microsecond=0)
    if 0 < float(raw) < 1:
        return moment.strftime("%H:%M:%S")
    return moment.strftime("%Y-%m-%d" if moment.time() == time() else "%Y-%m-%d %H:%M:%S")


def _cell_value(cell: ElementTree.Element, shared: list[str], days: set[str], first_day: datetime) -> str:
    kind = cell.get("t", "")
    if kind == "inlineStr":
        return " ".join("".join(t.text or "" for t in cell.iter(f"{_S}t")).split())
    val_el = cell.find(f"{_S}v")
    if val_el is None or val_el.text is None:
        return ""
    raw = val_el.text
    if kind == "s":
        try:
            pos = int(raw)
        except ValueError:
            return ""
        return shared[pos] if 0 <= pos < len(shared) else ""
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    return _as_day(raw, first_day) if cell.get("s") in days else " ".join(raw.split())


def _format_markdown_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    padded = [r + [""] * (width - len(r)) for r in rows]
    def _esc(val: str) -> str:
        return val.replace("|", "\\|").replace("\n", " ").strip()
    lines = ["| " + " | ".join(_esc(c) for c in padded[0]) + " |"]
    lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
    for row in padded[1:]:
        lines.append("| " + " | ".join(_esc(c) for c in row) + " |")
    return "\n".join(lines)


def _what_is_missing(rows: int, columns: int) -> str:
    """What a reader has to know about a table of which only a part is here. The model would call it the whole one."""
    parts = []
    if rows:
        parts.append(f"only the first {_XLSX_MAX_ROWS_PER_SHEET:,} rows of this sheet, {rows:,} more are left out")
    if columns > _XLSX_MAX_COLS:
        parts.append(f"only the first {_XLSX_MAX_COLS} of {columns:,} columns")
    return f"This is {' and '.join(parts)}. Do not count or add up from this." if parts else ""


def _read_xlsx(packed: zipfile.ZipFile) -> dict[str, Any]:
    """Read an `.xlsx` workbook using only stdlib zipfile + hardened XML parsing."""
    names = set(packed.namelist())
    if "xl/workbook.xml" not in names:
        raise DocumentProblem(BROKEN)

    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        ss_root = _xml(packed, "xl/sharedStrings.xml")
        for si in ss_root.findall(f"{_S}si"):
            text = "".join(t.text or "" for t in si.iter(f"{_S}t"))
            shared.append(" ".join(text.split()))

    targets: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in names:
        rels_root = _xml(packed, "xl/_rels/workbook.xml.rels")
        for rel in rels_root.findall(f"{_PKG_REL}Relationship"):
            rid = rel.get("Id", "")
            tgt = rel.get("Target", "").lstrip("/")
            if rid and tgt:
                targets[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"

    days = _day_styles(packed, names)
    wb_root = _xml(packed, "xl/workbook.xml")
    settings = wb_root.find(f"{_S}workbookPr")
    since_1904 = settings is not None and settings.get("date1904", "") in ("1", "true")  # an older Excel for Mac
    first_day = datetime(1904, 1, 1) if since_1904 else datetime(1899, 12, 30)
    sheet_entries: list[tuple[str, str]] = []
    for idx, sheet in enumerate(wb_root.iter(f"{_S}sheet"), 1):
        name = (sheet.get("name") or f"Sheet{idx}").strip()
        rid = sheet.get(f"{_REL}id", "")
        target = targets.get(rid, f"xl/worksheets/sheet{idx}.xml")
        if target in names:
            sheet_entries.append((name, target))
    if not sheet_entries:
        raise DocumentProblem(NO_WORDS)

    blocks: list[list[str]] = []
    headings: list[str] = []
    total_chars = 0
    for sheet_name, target in sheet_entries:
        ws_root = _xml(packed, target)
        rows_out: list[tuple[int, list[str]]] = []
        max_col = left_out = widest = 0
        for row_el in ws_root.iter(f"{_S}row"):
            if len(rows_out) >= _XLSX_MAX_ROWS_PER_SHEET:
                left_out += row_el.find(f"{_S}c/{_S}v") is not None or row_el.find(f"{_S}c/{_S}is") is not None
                continue
            row_num = int(row_el.get("r") or (len(rows_out) + 1))
            values: dict[int, str] = {}
            next_col = 0
            for cell in row_el.findall(f"{_S}c"):
                ref = cell.get("r", "")
                col = _col_index(ref) if ref else next_col
                next_col = col + 1
                val = _cell_value(cell, shared, days, first_day)
                if val:
                    widest = max(widest, col + 1)
                if col >= _XLSX_MAX_COLS:
                    continue
                if val:
                    values[col] = val
                    if col + 1 > max_col:
                        max_col = col + 1
            if values:
                row_vals = [values.get(c, "") for c in range(max_col)]
                rows_out.append((row_num, row_vals))
        if not rows_out:
            continue
        headings.append(sheet_name[:80])
        header_vals = rows_out[0][1]
        if max_col and len(header_vals) < max_col:
            header_vals = header_vals + [""] * (max_col - len(header_vals))
        for start in range(0, len(rows_out), _XLSX_CHUNK_ROWS):
            chunk = rows_out[start : start + _XLSX_CHUNK_ROWS]
            first_row = chunk[0][0]
            last_row = chunk[-1][0]
            table_rows = [vals + [""] * (max_col - len(vals)) for _, vals in chunk]
            if start > 0:
                table_rows = [header_vals, *table_rows]
            md = f"## {sheet_name} (rows {first_row}-{last_row})\n" + _format_markdown_table(table_rows)
            if missing := _what_is_missing(left_out, widest):
                md += f"\n\n[{missing}]"
            total_chars += len(md)
            if total_chars > _MAX_CHARS:
                raise DocumentProblem(TOO_LARGE)
            place = f"{sheet_name} (rows {first_row}-{last_row})"
            blocks.append([place, md])
    if not blocks:
        raise DocumentProblem(NO_WORDS)
    return {
        "unit": "sheet",
        "pages": 0,
        "sheets": len(headings),
        "headings": headings[:60],
        "blocks": blocks,
    }
