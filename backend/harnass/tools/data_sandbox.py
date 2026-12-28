"""Python on attached data files (the `analyze` tool), with charts that need no extra library.

The files (`.csv`, `.tsv`, `.xlsx`, `.json`) are copied into a folder that is deleted afterwards, and the
code of the model runs there in a process of its own, with limits for time, memory and file sizes. On Linux
the system walls that process in, see `walls`: it sees only this folder, and has no network and no other
programs. A system that cannot do that asks the user before every run, like before a command.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

from harnass.models import Attachment, ToolExecutionResult
from harnass.permissions.broker import PermissionDecision
from harnass.scrubber import SecretScrubber
from harnass.tools import walls


NAME = "run-sandbox"
MAX_CODE_CHARS = 32_000
MAX_STDOUT_CHARS = 8_000
MAX_STDERR_CHARS = 4_000
TIME_LIMIT_S = 35.0
CPU_LIMIT_S = 30
MEM_LIMIT_BYTES = 1024 * 1024 * 1024  # 1 GB
FILE_LIMIT_BYTES = 50 * 1024 * 1024  # 50 MB
NOFILE_LIMIT = 64
WALLED = "--walled"
NO_WALLS = 77  # how the process says that it could not be walled in, and has run nothing
MAX_OUTPUT_CHARTS = 6
MAX_CHART_BYTES = 5 * 1024 * 1024

# What such code usually imports. An installed app only has the parts of Python that somebody names
USUAL_MODULES = (
    "bisect", "calendar", "collections", "colorsys", "csv", "datetime", "decimal", "difflib", "fractions",
    "functools", "heapq", "html", "io", "itertools", "json", "math", "operator", "pathlib", "random", "re",
    "sqlite3", "statistics", "string", "textwrap", "time", "typing", "unicodedata", "zipfile", "zoneinfo",
)  # fmt: skip

DATA_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx", ".json", ".jsonl"})

# Pure-Python helper exposed inside the sandbox so charts work without matplotlib/pandas.
_HARNASS_PLOT_SOURCE = '''"""Zero-dependency CSV/TSV/JSON/XLSX loader and SVG chart helper for harnassLLM."""
from __future__ import annotations
import csv
import html
import io
import json
import math
import os
import re
import zipfile
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

OUT_DIR = Path(os.environ.get("HARNASS_OUT_DIR", "out"))
DATA_DIR = Path(os.environ.get("HARNASS_DATA_DIR", "data"))


def _svg_shell(title: str, body: str, width: int = 720, height: int = 400) -> str:
    safe_title = html.escape(str(title or "Chart"))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" style="font-family:system-ui,sans-serif;background:#ffffff;color:#1c1917">'
        f'<text x="{width // 2}" y="28" text-anchor="middle" fill="#1c1917" font-size="16" font-weight="600">{safe_title}</text>'
        f"{body}</svg>"
    )


def _save_svg(filename: str, svg: str) -> str:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    name = Path(filename).name
    if not name.endswith(".svg"):
        name = f"{name}.svg"
    target = (OUT_DIR / name).resolve()
    target.write_text(svg, encoding="utf-8")
    return str(target)


def bar(labels, values, *, title="Bar chart", filename="chart.svg", color="#c2410c"):
    labels = [str(x) for x in labels]
    nums = [float(v) for v in values]
    if not labels or len(labels) != len(nums):
        raise ValueError("labels and values must be non-empty and the same length")
    w, h, pad_l, pad_r, pad_t, pad_b = 720, 400, 64, 24, 52, 72
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b
    max_v = max(max(nums), 0.0)
    min_v = min(min(nums), 0.0)
    span = (max_v - min_v) or 1.0
    zero_y = pad_t + plot_h * (max_v / span)
    step = plot_w / len(nums)
    bw = max(6.0, step * 0.68)
    parts = [f'<line x1="{pad_l}" y1="{zero_y:.1f}" x2="{w - pad_r}" y2="{zero_y:.1f}" stroke="#a8a29e" stroke-width="1"/>']
    for i, (lbl, val) in enumerate(zip(labels, nums)):
        x = pad_l + i * step + (step - bw) / 2
        y_val = pad_t + plot_h * ((max_v - val) / span)
        y = min(y_val, zero_y)
        bh = max(1.0, abs(zero_y - y_val))
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3" fill="{html.escape(color)}"/>')
        parts.append(f'<text x="{x + bw / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" fill="#44403c" font-size="11">{val:g}</text>')
        short = html.escape(lbl[:14])
        parts.append(f'<text x="{x + bw / 2:.1f}" y="{h - pad_b + 18}" text-anchor="middle" fill="#57534e" font-size="11">{short}</text>')
    return _save_svg(filename, _svg_shell(title, "".join(parts), w, h))


def line(xs, ys, *, title="Line chart", filename="chart.svg", color="#2563eb"):
    nums = [float(v) for v in ys]
    if not nums:
        raise ValueError("ys must be non-empty")
    labels = [str(x) for x in xs] if xs is not None else [str(i + 1) for i in range(len(nums))]
    w, h, pad_l, pad_r, pad_t, pad_b = 720, 400, 64, 24, 52, 64
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b
    max_v, min_v = max(nums), min(nums)
    span = (max_v - min_v) or 1.0
    pts = []
    parts = []
    for i, val in enumerate(nums):
        x = pad_l + (plot_w * i / max(1, len(nums) - 1))
        y = pad_t + plot_h * ((max_v - val) / span)
        pts.append(f"{x:.1f},{y:.1f}")
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{html.escape(color)}"/>')
        if len(nums) <= 12 or i in (0, len(nums) - 1, len(nums) // 2):
            parts.append(f'<text x="{x:.1f}" y="{h - pad_b + 18}" text-anchor="middle" fill="#57534e" font-size="11">{html.escape(labels[i][:12])}</text>')
    poly = f'<polyline fill="none" stroke="{html.escape(color)}" stroke-width="2.5" points="{" ".join(pts)}"/>'
    return _save_svg(filename, _svg_shell(title, poly + "".join(parts), w, h))


def scatter(xs, ys, *, title="Scatter plot", filename="chart.svg", color="#059669"):
    fx = [float(v) for v in xs]
    fy = [float(v) for v in ys]
    if not fx or len(fx) != len(fy):
        raise ValueError("xs and ys must be non-empty and the same length")
    w, h, pad_l, pad_r, pad_t, pad_b = 720, 400, 64, 24, 52, 56
    plot_w, plot_h = w - pad_l - pad_r, h - pad_t - pad_b
    x_min, x_max = min(fx), max(fx)
    y_min, y_max = min(fy), max(fy)
    x_span = (x_max - x_min) or 1.0
    y_span = (y_max - y_min) or 1.0
    parts = [f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#d6d3d1"/>']
    for xv, yv in zip(fx, fy):
        x = pad_l + plot_w * ((xv - x_min) / x_span)
        y = pad_t + plot_h * ((y_max - yv) / y_span)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{html.escape(color)}" fill-opacity="0.85"/>')
    return _save_svg(filename, _svg_shell(title, "".join(parts), w, h))


def histogram(values, *, bins=10, title="Histogram", filename="chart.svg", color="#b45309"):
    nums = [float(v) for v in values]
    if not nums:
        raise ValueError("values must be non-empty")
    bins = max(1, min(40, int(bins)))
    lo, hi = min(nums), max(nums)
    span = (hi - lo) or 1.0
    counts = [0] * bins
    for v in nums:
        idx = min(bins - 1, int(((v - lo) / span) * bins))
        counts[idx] += 1
    labels = [f"{lo + span * i / bins:.1f}" for i in range(bins)]
    return bar(labels, counts, title=title, filename=filename, color=color)


def _text_of(path):
    """Decode a table as Excel and others save it: UTF-8 with or without a mark, UTF-16, or the letters of Windows."""
    raw = path.read_bytes()
    if raw[:2] in (b"\\xff\\xfe", b"\\xfe\\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _names_of(header, width):
    """A name for every column. Empty ones are col0, col1 and so on, and a name that comes twice gets a number."""
    names = []
    for i in range(width):
        name = str(header[i]).strip() if i < len(header) and str(header[i]).strip() else f"col{i}"
        count = 2
        while name in names:
            name = f"{str(header[i]).strip()}_{count}"
            count += 1
        names.append(name)
    return names


def _rows_to_dicts(rows):
    rows = [r for r in rows if any(str(v).strip() for v in r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    names = _names_of(rows[0], width)
    return [dict(zip(names, list(r) + [""] * (width - len(r)))) for r in rows[1:]]


def _day_styles(zf, ns):
    """Which cell styles show a day or a time. Excel keeps those as numbers of days."""
    if "xl/styles.xml" not in zf.namelist():
        return set()
    root = ET.fromstring(zf.read("xl/styles.xml"))
    days = set(range(14, 23)) | {45, 47}
    for own in root.iter(f"{ns}numFmt"):
        shown = re.sub(r'"[^"]*"|\\[[^\\]]*\\]|\\\\.', "", own.get("formatCode", ""))
        lasts = re.search(r"\\[[hms]+\\]", own.get("formatCode", ""), re.I)  # how long something took is a plain number
        if re.search(r"[ymdhs]", shown, re.I) and "General" not in shown and not lasts:
            days.add(int(own.get("numFmtId", "0")))
    formats = root.find(f"{ns}cellXfs")
    return {str(i) for i, xf in enumerate(formats if formats is not None else ()) if int(xf.get("numFmtId", "0")) in days}


def _as_day(raw, first_day):
    try:
        moment = first_day + timedelta(days=float(raw))
    except (ValueError, OverflowError):
        return raw
    moment = (moment + timedelta(milliseconds=500)).replace(microsecond=0)
    if 0 < float(raw) < 1:
        return moment.strftime("%H:%M:%S")
    return moment.strftime("%Y-%m-%d") if moment.time() == dt_time() else moment.isoformat(sep=" ")


def _xlsx_rows(path):
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
        names = zf.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).findall(f"{ns}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{ns}t")))
        sheets = [n for n in names if re.fullmatch(r"xl/worksheets/sheet\\d+\\.xml", n)]
        if not sheets:
            return []
        first_day = datetime(1899, 12, 30)
        if "xl/workbook.xml" in names and re.search(rb'date1904="(?:1|true)"', zf.read("xl/workbook.xml")):
            first_day = datetime(1904, 1, 1)
        days = _day_styles(zf, ns)
        rows = []
        for row_el in ET.fromstring(zf.read(min(sheets, key=lambda n: int(re.search(r"\\d+", n)[0])))).iter(f"{ns}row"):
            vals = []
            for c in row_el.findall(f"{ns}c"):
                letters = re.match(r"[A-Za-z]*", c.get("r", ""))[0].upper()
                at = 0
                for letter in letters:
                    at = at * 26 + ord(letter) - 64
                vals += [""] * (at - 1 - len(vals))  # empty cells are left out in the file
                t, v = c.get("t", ""), c.find(f"{ns}v")
                raw = v.text if v is not None and v.text is not None else ""
                if t == "inlineStr":
                    raw = "".join(x.text or "" for x in c.iter(f"{ns}t"))
                elif t == "s":
                    raw = shared[int(raw)] if raw.isdigit() and int(raw) < len(shared) else raw
                elif t == "b":
                    raw = "TRUE" if raw == "1" else "FALSE"
                elif raw and c.get("s") in days:
                    raw = _as_day(raw, first_day)
                vals.append(raw)
            rows.append(vals)
        return rows


def load_table(name: str):
    """Load a CSV, TSV, JSON, or XLSX file from DATA_DIR into a list of dicts."""
    path = (DATA_DIR / name).resolve()
    if not path.is_relative_to(DATA_DIR.resolve()) or not path.is_file():
        raise FileNotFoundError(f"Data file not found: {name}")
    suf = path.suffix.lower()
    if suf in (".csv", ".tsv"):
        text = _text_of(path)
        first = re.sub(r'"[^"]*"', "", next((ln for ln in text.splitlines() if ln.strip()), ""))
        # In many countries, Excel puts a semicolon between the cells
        delim = max("\\t,;|" if suf == ".tsv" else ",;\\t|", key=first.count)
        return _rows_to_dicts(list(csv.reader(io.StringIO(text, newline=""), delimiter=delim)))
    if suf == ".json":
        data = json.loads(_text_of(path))
        return data if isinstance(data, list) else [data]
    if suf == ".jsonl":
        return [json.loads(ln) for ln in _text_of(path).splitlines() if ln.strip()]
    if suf == ".xlsx":
        return _rows_to_dicts(_xlsx_rows(path))
    raise ValueError(f"Unsupported format: {suf}")


def markdown_table(rows, max_rows=20):
    if not rows:
        return "(no rows)"
    cols = list(rows[0].keys())
    lines = ["| " + " | ".join(str(c) for c in cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    for row in rows[:max_rows]:
        lines.append("| " + " | ".join(str(row.get(c, "")).replace("|", "\\\\|") for c in cols) + " |")
    return "\\n".join(lines)
'''


def _command(script_path: Path, *, walled: bool) -> list[str]:
    # With -P the folder of the analysis is not one that Python itself has to read
    program = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-P", "-m", "harnass"]
    return [*program, NAME, *([WALLED] if walled else []), str(script_path)]


def _wall_in(workdir: Path, code_dir: Path, data_dir: Path, writable: list[Path]) -> None:
    """Lock this process into the folder of the analysis, and look whether the lock holds."""
    outside = workdir / "outside.txt"
    outside.write_text("Nobody behind the walls can read this.", encoding="utf-8")
    walls.raise_walls([*walls.python_files(), code_dir, data_dir], writable, listable=[workdir])
    try:
        outside.read_text(encoding="utf-8")
    except PermissionError:
        return
    raise OSError("The walls do not hold.")


def main(arguments: list[str]) -> int:
    """Subprocess entry point: set the limits, raise the walls, run the script."""
    import builtins
    import socket
    import subprocess
    import traceback

    walled = WALLED in arguments
    arguments = [a for a in arguments if a != WALLED]
    if not arguments:
        sys.stderr.write("Missing script path.\n")
        return 2
    script_path = Path(arguments[0]).resolve()
    code_dir = script_path.parent
    workdir = code_dir.parent
    out_dir, data_dir, tmp_dir = workdir / "out", workdir / "data", workdir / "tmp"
    for folder in (out_dir, data_dir, tmp_dir):
        folder.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(tmp_dir)
    sys.path.insert(0, str(code_dir))
    source = script_path.read_text(encoding="utf-8")

    # Resource caps (POSIX only; skip RLIMIT_AS failures on restricted runners cleanly)
    if sys.platform != "win32":
        import resource

        for limit, val in (
            (resource.RLIMIT_CPU, (CPU_LIMIT_S, CPU_LIMIT_S)),
            (resource.RLIMIT_FSIZE, (FILE_LIMIT_BYTES, FILE_LIMIT_BYTES)),
            (resource.RLIMIT_NOFILE, (NOFILE_LIMIT, NOFILE_LIMIT)),
            (resource.RLIMIT_AS, (MEM_LIMIT_BYTES, MEM_LIMIT_BYTES)),
        ):
            try:
                resource.setrlimit(limit, val)
            except (ValueError, OSError):
                pass

    os.chdir(workdir)
    if walled:
        try:
            _wall_in(workdir, code_dir, data_dir, [out_dir, tmp_dir])
        except OSError as exc:
            sys.stderr.write(f"{exc}\n")
            return NO_WALLS

    # Clear words for what the walls refuse anyway. Alone, this would stop nobody
    def _blocked(*_a: Any, **_kw: Any) -> Any:
        raise PermissionError("Network and subprocess execution are blocked inside the data sandbox.")

    socket.socket = _blocked  # type: ignore[assignment]
    socket.create_connection = _blocked  # type: ignore[assignment]
    subprocess.Popen = _blocked  # type: ignore[assignment]
    subprocess.run = _blocked  # type: ignore[assignment]
    os.system = _blocked  # type: ignore[assignment]
    os.popen = _blocked  # type: ignore[assignment]
    os.execv = _blocked  # type: ignore[assignment]
    os.execve = _blocked  # type: ignore[assignment]

    real_open = builtins.open

    def _guarded_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(flag in mode for flag in ("w", "a", "x", "+")) and isinstance(file, (str, bytes, os.PathLike)):
            target = Path(os.fsdecode(file))
            resolved = (workdir / target).resolve() if not target.is_absolute() else target.resolve()
            if not any(resolved.is_relative_to(folder) for folder in (out_dir, tmp_dir)):
                raise PermissionError(f"Sandbox writes are only allowed inside out/: {target}")
        return real_open(file, mode, *args, **kwargs)

    builtins.open = _guarded_open  # type: ignore[assignment]

    ns: dict[str, Any] = {
        "__name__": "__main__",
        "DATA_DIR": data_dir,
        "OUT_DIR": out_dir,
    }
    try:
        exec(compile(source, "analysis.py", "exec"), ns)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    except Exception:
        traceback.print_exc(limit=8)
        return 1
    return 0


def _collect_data_attachments(attachments: list[Attachment]) -> list[Attachment]:
    found: list[Attachment] = []
    seen: set[str] = set()
    for att in attachments:
        if att.id in seen:
            continue
        suffix = Path(att.name).suffix.lower()
        if suffix in DATA_EXTENSIONS and Path(att.path).is_file():
            seen.add(att.id)
            found.append(att)
    return found


def _refused(tool_call_id: str, reason: str) -> ToolExecutionResult:
    return ToolExecutionResult(tool_call_id=tool_call_id, tool_name="analyze", ok=False, output="", error=reason)


async def _run_script(script_path: Path, *, walled: bool) -> tuple[int | None, bytes, bytes]:
    """Run the script in a process of its own. Without a return code, the time was up."""
    workdir = script_path.parent.parent
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "HARNASS_DATA_DIR": str(workdir / "data"),
        "HARNASS_OUT_DIR": str(workdir / "out"),
        "MPLBACKEND": "Agg",
    }
    if sys.platform == "win32":  # without these no Python starts there
        env |= {k: os.environ[k] for k in ("SYSTEMROOT", "TEMP", "TMP", "PATH") if k in os.environ}
    proc = await asyncio.create_subprocess_exec(
        *_command(script_path, walled=walled),
        cwd=str(workdir),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=sys.platform != "win32",
    )

    def stop() -> None:
        with suppress(ProcessLookupError, PermissionError):
            if sys.platform == "win32":
                proc.kill()
            else:  # with everything it has started
                os.killpg(proc.pid, signal.SIGKILL)

    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=TIME_LIMIT_S)
        return proc.returncode, out, err
    except asyncio.TimeoutError:
        stop()
        out, err = await proc.communicate()
        return None, out, err
    finally:  # also when the user presses Stop
        stop()


async def run_analysis(
    code: str,
    *,
    attachments: Iterable[Attachment] = (),
    save_dir: Path | None = None,
    title: str = "Analysis",
    tool_call_id: str = "analyze",
    ask: Callable[[], Awaitable[PermissionDecision]] | None = None,
) -> ToolExecutionResult:
    """Run Python code on the attached data files and collect the charts it drew.

    Behind walls it runs at once. Without them, `ask` has to say yes first.
    """
    if not code or not code.strip():
        return ToolExecutionResult(
            tool_call_id=tool_call_id,
            tool_name="analyze",
            ok=False,
            output="",
            error="No Python code was provided to analyze.",
        )
    if len(code) > MAX_CODE_CHARS:
        return ToolExecutionResult(
            tool_call_id=tool_call_id,
            tool_name="analyze",
            ok=False,
            output="",
            error=f"Code is too long ({len(code):,} chars; max {MAX_CODE_CHARS:,}).",
        )

    with tempfile.TemporaryDirectory(prefix="harnass-data-") as tmp:
        workdir = Path(tmp).resolve()
        code_dir, data_dir, out_dir = workdir / "code", workdir / "data", workdir / "out"
        for folder in (code_dir, data_dir, out_dir):
            folder.mkdir(parents=True, exist_ok=True)

        # Copy data attachments read-only into data/
        copied_names: list[str] = []
        for att in _collect_data_attachments(list(attachments)):
            safe = Path(att.name.replace("\\", "/")).name
            if not safe:
                continue
            dst = data_dir / safe
            try:
                shutil.copy2(att.path, dst)
                os.chmod(dst, 0o444)
                copied_names.append(safe)
            except OSError:
                continue

        (code_dir / "harnass_plot.py").write_text(_HARNASS_PLOT_SOURCE, encoding="utf-8")
        script_path = code_dir / "analysis.py"
        script_path.write_text(code, encoding="utf-8")

        walled = walls.available()
        returncode: int | None = NO_WALLS
        if walled:
            returncode, stdout_b, stderr_b = await _run_script(script_path, walled=True)
        if not walled or returncode == NO_WALLS:
            if ask is None:
                return _refused(tool_call_id, "This computer cannot wall the code in, and nobody can be asked.")
            decision = await ask()
            if not decision.allowed:
                return _refused(tool_call_id, f"The code was not run. {decision.reason}".strip())
            returncode, stdout_b, stderr_b = await _run_script(script_path, walled=False)
        timed_out = returncode is None

        stdout = SecretScrubber.scrub(stdout_b.decode("utf-8", "replace"))[:MAX_STDOUT_CHARS].strip()
        stderr = SecretScrubber.scrub(stderr_b.decode("utf-8", "replace"))[:MAX_STDERR_CHARS].strip()

        saved_charts: list[dict[str, Any]] = []
        if save_dir is not None:
            save_dir.mkdir(parents=True, exist_ok=True)
        for chart_path in sorted(out_dir.iterdir()):
            if len(saved_charts) >= MAX_OUTPUT_CHARTS:
                break
            # A link could point to a file that has nothing to do with the analysis
            if chart_path.is_symlink() or not chart_path.is_file():
                continue
            if chart_path.suffix.lower() not in (".svg", ".png"):
                continue
            if chart_path.stat().st_size > MAX_CHART_BYTES:
                continue
            att_id = uuid.uuid4().hex[:12]
            mime = "image/svg+xml" if chart_path.suffix.lower() == ".svg" else "image/png"
            if save_dir is not None:
                dst = save_dir / att_id
                shutil.copy2(chart_path, dst)
                meta = {
                    "id": att_id,
                    "name": chart_path.name,
                    "kind": "image",
                    "mime": mime,
                    "size": dst.stat().st_size,
                    "path": str(dst),
                }
                (save_dir / f"{att_id}.json").write_text(json.dumps(meta), encoding="utf-8")
                saved_charts.append({"id": att_id, "name": chart_path.name, "mime": mime})
            else:
                saved_charts.append({"id": att_id, "name": chart_path.name, "mime": mime})

        parts: list[str] = []
        if title:
            parts.append(f"[{title}]")
        if copied_names:
            parts.append("Files in DATA_DIR: " + ", ".join(copied_names))
        if stdout:
            parts.append(stdout)
        if saved_charts:
            chart_lines = [f"![{c['name']}](attachment:{c['id']})" for c in saved_charts]
            parts.append("Charts saved:\n" + "\n".join(chart_lines))
        output = "\n\n".join(parts) if parts else "(completed with no printed output)"

        ok = returncode == 0
        error: str | None = None
        if timed_out:
            error = f"Analysis timed out after {int(TIME_LIMIT_S)}s."
        elif returncode != 0:
            error = stderr or f"Analysis exited with code {returncode}."

        return ToolExecutionResult(
            tool_call_id=tool_call_id,
            tool_name="analyze",
            ok=ok,
            output=output,
            error=error,
            is_mutating=False,
        )
