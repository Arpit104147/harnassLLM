"""Isolated Python data-analysis sandbox (`analyze` tool) with built-in pure-Python SVG charting.

Attached data files (`.csv`, `.tsv`, `.xlsx`, `.json`) are copied read-only into an ephemeral
temporary directory and user/model Python runs inside a resource-capped subprocess with scrubbed
environment variables, blocked network/subprocess calls, and writes restricted to `out/`.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from harnass.models import Attachment, ToolCall, ToolExecutionResult
from harnass.scrubber import SecretScrubber


NAME = "run-sandbox"
MAX_CODE_CHARS = 32_000
MAX_STDOUT_CHARS = 8_000
MAX_STDERR_CHARS = 4_000
TIME_LIMIT_S = 35.0
CPU_LIMIT_S = 30
MEM_LIMIT_BYTES = 1024 * 1024 * 1024  # 1 GB
FILE_LIMIT_BYTES = 50 * 1024 * 1024  # 50 MB
NOFILE_LIMIT = 64
MAX_OUTPUT_CHARTS = 6
MAX_CHART_BYTES = 5 * 1024 * 1024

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
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

OUT_DIR = Path(os.environ.get("HARNASS_OUT_DIR", "out"))
DATA_DIR = Path(os.environ.get("HARNASS_DATA_DIR", "data"))


def _svg_shell(title: str, body: str, width: int = 720, height: int = 400) -> str:
    safe_title = html.escape(str(title or "Chart"))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" style="font-family:system-ui,sans-serif;background:#18181b;color:#f4f4f5">'
        f'<text x="{width // 2}" y="28" text-anchor="middle" fill="#f4f4f5" font-size="16" font-weight="600">{safe_title}</text>'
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


def bar(labels, values, *, title="Bar chart", filename="chart.svg", color="#d97757"):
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
    parts = [f'<line x1="{pad_l}" y1="{zero_y:.1f}" x2="{w - pad_r}" y2="{zero_y:.1f}" stroke="#52525b" stroke-width="1"/>']
    for i, (lbl, val) in enumerate(zip(labels, nums)):
        x = pad_l + i * step + (step - bw) / 2
        y_val = pad_t + plot_h * ((max_v - val) / span)
        y = min(y_val, zero_y)
        bh = max(1.0, abs(zero_y - y_val))
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3" fill="{html.escape(color)}"/>')
        parts.append(f'<text x="{x + bw / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" fill="#e4e4e7" font-size="11">{val:g}</text>')
        short = html.escape(lbl[:14])
        parts.append(f'<text x="{x + bw / 2:.1f}" y="{h - pad_b + 18}" text-anchor="middle" fill="#a1a1aa" font-size="11">{short}</text>')
    return _save_svg(filename, _svg_shell(title, "".join(parts), w, h))


def line(xs, ys, *, title="Line chart", filename="chart.svg", color="#60a5fa"):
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
            parts.append(f'<text x="{x:.1f}" y="{h - pad_b + 18}" text-anchor="middle" fill="#a1a1aa" font-size="11">{html.escape(labels[i][:12])}</text>')
    poly = f'<polyline fill="none" stroke="{html.escape(color)}" stroke-width="2.5" points="{" ".join(pts)}"/>'
    return _save_svg(filename, _svg_shell(title, poly + "".join(parts), w, h))


def scatter(xs, ys, *, title="Scatter plot", filename="chart.svg", color="#34d399"):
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
    parts = [f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#3f3f46"/>']
    for xv, yv in zip(fx, fy):
        x = pad_l + plot_w * ((xv - x_min) / x_span)
        y = pad_t + plot_h * ((y_max - yv) / y_span)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{html.escape(color)}" fill-opacity="0.85"/>')
    return _save_svg(filename, _svg_shell(title, "".join(parts), w, h))


def histogram(values, *, bins=10, title="Histogram", filename="chart.svg", color="#f59e0b"):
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


def load_table(name: str):
    """Load a CSV, TSV, JSON, or XLSX file from DATA_DIR into a list of dicts."""
    path = (DATA_DIR / name).resolve()
    if not path.is_relative_to(DATA_DIR.resolve()) or not path.is_file():
        raise FileNotFoundError(f"Data file not found: {name}")
    suf = path.suffix.lower()
    if suf in (".csv", ".tsv"):
        delim = "\\t" if suf == ".tsv" else ","
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter=delim))
    if suf == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else [data]
    if suf == ".jsonl":
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if suf == ".xlsx":
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
            shared = []
            if "xl/sharedStrings.xml" in zf.namelist():
                for si in ET.fromstring(zf.read("xl/sharedStrings.xml")).findall(f"{ns}si"):
                    shared.append("".join(t.text or "" for t in si.iter(f"{ns}t")))
            sheet_name = next((n for n in sorted(zf.namelist()) if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")), "")
            if not sheet_name:
                return []
            ws = ET.fromstring(zf.read(sheet_name))
            rows = []
            for row_el in ws.iter(f"{ns}row"):
                vals = []
                for c in row_el.findall(f"{ns}c"):
                    t = c.get("t", "")
                    if t == "inlineStr":
                        vals.append("".join(x.text or "" for x in c.iter(f"{ns}t")))
                    else:
                        v = c.find(f"{ns}v")
                        raw = v.text if v is not None and v.text is not None else ""
                        vals.append(shared[int(raw)] if t == "s" and raw.isdigit() and int(raw) < len(shared) else raw)
                if any(vals):
                    rows.append(vals)
            if not rows:
                return []
            header = [str(h or f"col{i}") for i, h in enumerate(rows[0])]
            return [dict(zip(header, r + [""] * (len(header) - len(r)))) for r in rows[1:]]
    raise ValueError(f"Unsupported format: {suf}")


def markdown_table(rows, max_rows=20):
    if not rows:
        return "(no rows)"
    cols = list(rows[0].keys())
    lines = ["| " + " | ".join(str(c) for c in cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    for row in rows[:max_rows]:
        lines.append("| " + " | ".join(str(row.get(c, "")).replace("|", "\\|") for c in cols) + " |")
    return "\\n".join(lines)
'''


def _command(script_path: Path) -> list[str]:
    program = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "harnass"]
    return [*program, NAME, str(script_path)]


def main(arguments: list[str]) -> int:
    """Subprocess entry point: enforce resource limits, block net/subprocess, run analysis script."""
    import builtins
    import io
    import socket
    import subprocess
    import traceback

    if not arguments:
        sys.stderr.write("Missing script path.\n")
        return 2
    script_path = Path(arguments[0]).resolve()
    workdir = script_path.parent.resolve()
    out_dir = (workdir / "out").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = (workdir / "data").resolve()
    sys.path.insert(0, str(workdir))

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
            if not resolved.is_relative_to(out_dir):
                raise PermissionError(f"Sandbox writes are only allowed inside out/: {target}")
        return real_open(file, mode, *args, **kwargs)

    builtins.open = _guarded_open  # type: ignore[assignment]

    source = script_path.read_text(encoding="utf-8")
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


async def run_analysis(
    code: str,
    *,
    attachments: list[Attachment] = (),  # type: ignore[assignment]
    save_dir: Path | None = None,
    title: str = "Analysis",
    tool_call_id: str = "analyze",
) -> ToolExecutionResult:
    """Execute Python code in an isolated resource-capped sandbox and collect charts."""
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
        workdir = Path(tmp)
        data_dir = workdir / "data"
        out_dir = workdir / "out"
        data_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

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

        (workdir / "harnass_plot.py").write_text(_HARNASS_PLOT_SOURCE, encoding="utf-8")
        script_path = workdir / "analysis.py"
        script_path.write_text(code, encoding="utf-8")

        env = {
            "PATH": "/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "HARNASS_DATA_DIR": str(data_dir),
            "HARNASS_OUT_DIR": str(out_dir),
            "MPLBACKEND": "Agg",
        }
        proc = await asyncio.create_subprocess_exec(
            *_command(script_path),
            cwd=str(workdir),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        timed_out = False
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=TIME_LIMIT_S)
        except asyncio.TimeoutError:
            timed_out = True
            proc.kill()
            stdout_b, stderr_b = await proc.communicate()

        stdout = SecretScrubber.scrub(stdout_b.decode("utf-8", "replace"))[:MAX_STDOUT_CHARS].strip()
        stderr = SecretScrubber.scrub(stderr_b.decode("utf-8", "replace"))[:MAX_STDERR_CHARS].strip()

        saved_charts: list[dict[str, Any]] = []
        if save_dir is not None:
            save_dir.mkdir(parents=True, exist_ok=True)
        for chart_path in sorted(out_dir.iterdir()):
            if len(saved_charts) >= MAX_OUTPUT_CHARTS:
                break
            if not chart_path.is_file() or chart_path.suffix.lower() not in (".svg", ".png"):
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

        ok = not timed_out and proc.returncode == 0
        error: str | None = None
        if timed_out:
            error = f"Analysis timed out after {int(TIME_LIMIT_S)}s."
        elif proc.returncode != 0:
            error = stderr or f"Analysis exited with code {proc.returncode}."

        return ToolExecutionResult(
            tool_call_id=tool_call_id,
            tool_name="analyze",
            ok=ok,
            output=output,
            error=error,
            is_mutating=False,
        )
