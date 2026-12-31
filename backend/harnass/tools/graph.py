"""Phase 3 Graphify zero-token AST pipeline, workspace guard, and graph_query tool."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import networkx as nx
from graphify.analyze import god_nodes as graphify_god_nodes
from graphify.detect import CODE_EXTENSIONS
from pydantic import BaseModel, Field

from harnass import build_map
from harnass.config import HarnessConfig
from harnass.engine.prompt import (
    _IGNORED_SCAN_DIRS,
    _PRIMARY_CODE_EXTENSIONS,
    _blocked_non_code_roots,
)
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult


class WorkspaceGraphCheck(BaseModel):
    """Result of checking whether a workspace is a safe, indexable code repository."""

    eligible: bool
    status: Literal["codebase", "skipped_blocked_dir", "skipped_non_code", "skipped_too_large"]
    reason: str
    code_files: int = 0
    total_files: int = 0
    newest_code_mtime: float = 0.0


class GraphBuildResult(BaseModel):
    """Structured result from building or updating `graphify-out/graph.json`."""

    ok: bool
    status: Literal["built", "updated", "fresh", "skipped", "error"]
    message: str
    nodes_count: int = 0
    edges_count: int = 0
    communities_count: int = 0
    graph_path: str | None = None
    duration_ms: float = 0.0


class MapFile(BaseModel):
    """One file in the picture of a project, with how many functions, classes and so on it has."""

    path: str
    parts: int


class MapLink(BaseModel):
    """A file that uses another one, and how often."""

    source: str
    target: str
    times: int


class MapPart(BaseModel):
    """A function or a class, and how many others use it."""

    name: str
    file: str
    line: int | None = None
    used: int = 0


class MapView(BaseModel):
    """What the screen draws: the files that have most to do with each other, and their most used parts."""

    files: list[MapFile] = Field(default_factory=list)
    links: list[MapLink] = Field(default_factory=list)
    parts: list[MapPart] = Field(default_factory=list)
    more_files: int = 0


_USES = frozenset({"calls", "indirect_call", "inherits", "imports", "imports_from", "references", "uses"})


def _uses_without_import(root: Path) -> list[tuple[str, str, str]]:
    """The scripts that a web page loads, and what they take from each other. The graph only knows imports."""
    from harnass.engine.name_check import NameCheck
    from harnass.tools.written_files import walk

    names = [Path(e.path).relative_to(root).as_posix() for e in walk(root) if e.name.endswith((".html", ".htm", ".js"))]
    if not any(name.endswith((".html", ".htm")) for name in names):
        return []
    try:
        return NameCheck(root, names).uses_without_import()
    except Exception:  # a picture with fewer arrows is better than none
        return []


def _text_of(path: Path) -> str:
    try:
        return path.read_text("utf-8", "replace") if path.stat().st_size < 400_000 else ""
    except OSError:
        return ""


@dataclass
class _LoadedGraph:
    """In-memory indexed view of a parsed `graphify-out/graph.json`."""

    mtime: float
    raw: dict[str, Any]
    nx_graph: nx.Graph
    nodes_by_id: dict[str, dict[str, Any]]
    outbound: dict[str, list[dict[str, Any]]]
    inbound: dict[str, list[dict[str, Any]]]
    communities_count: int


def _loc_str(node: dict[str, Any]) -> str:
    src = str(node.get("source_file") or "")
    loc = str(node.get("source_location") or "")
    if src and loc:
        return f"{src}:{loc}"
    return src or loc or "unknown"


def _strip_parens(text: str) -> str:
    return text[:-2] if text.endswith("()") else text


def _bound_lines(lines: list[str], *, max_lines: int = 45, max_chars: int = 1400) -> str:
    clipped = lines[:max_lines]
    body = "\n".join(clipped)
    omitted = len(lines) - len(clipped)
    if len(body) > max_chars:
        body = body[: max_chars - 60].rsplit("\n", 1)[0]
        body += f"\n... (truncated at {max_chars} chars)"
    elif omitted > 0:
        body += f"\n... ({omitted} more lines omitted)"
    return body


def _parse_path_endpoints(target: str, tc_args: dict[str, Any]) -> tuple[str, str] | None:
    if tc_args.get("from") and tc_args.get("to"):
        return str(tc_args["from"]).strip(), str(tc_args["to"]).strip()
    raw = target.strip()
    if not raw:
        return None
    for sep in (" -> ", " => ", " to ", ",", "|", "->"):
        if sep in raw:
            parts = [p.strip() for p in raw.split(sep, 1) if p.strip()]
            if len(parts) == 2:
                return parts[0], parts[1]
    ws_parts = raw.split()
    if len(ws_parts) == 2:
        return ws_parts[0], ws_parts[1]
    return None


class GraphManager:
    """Manages zero-token Graphify AST indexing, staleness checks, and queries."""

    def __init__(self, config: HarnessConfig) -> None:
        self.config = config
        self._locks: dict[Path, asyncio.Lock] = {}
        self._last_build_monotonic: dict[Path, float] = {}
        self._cache: dict[Path, _LoadedGraph] = {}

    def invalidate(self, workspace_root: Path | str) -> None:
        """Clear debounce & graph cache after local code edits so next query refreshes."""
        ws = Path(workspace_root).expanduser().resolve()
        self._last_build_monotonic.pop(ws, None)
        self._cache.pop(ws, None)

    def _get_lock(self, ws_root: Path) -> asyncio.Lock:
        lock = self._locks.get(ws_root)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[ws_root] = lock
        return lock

    def inspect_workspace(
        self, workspace_root: Path | str
    ) -> tuple[WorkspaceGraphCheck, dict[str, float]]:
        """Check workspace safety limits and gather tracked code file mtimes."""
        ws = Path(workspace_root).expanduser().resolve()
        if not ws.exists() or not ws.is_dir():
            return (
                WorkspaceGraphCheck(
                    eligible=False,
                    status="skipped_blocked_dir",
                    reason=f"Workspace path is not a directory: `{ws}`.",
                ),
                {},
            )

        if ws in _blocked_non_code_roots():
            return (
                WorkspaceGraphCheck(
                    eligible=False,
                    status="skipped_blocked_dir",
                    reason=f"Skipped non-project system/home folder `{ws}` from AST indexing.",
                ),
                {},
            )

        code_mtimes: dict[str, float] = {}
        primary_code_count = 0
        total_files = 0
        newest_mtime = 0.0
        started = time.monotonic()

        for root, dirs, files in os.walk(ws, followlinks=False):
            if time.monotonic() - started > 2.5:
                return (
                    WorkspaceGraphCheck(
                        eligible=False,
                        status="skipped_too_large",
                        reason="Skipped AST indexing: workspace directory walk exceeded 2.5s budget.",
                        code_files=len(code_mtimes),
                        total_files=total_files,
                    ),
                    {},
                )
            dirs[:] = sorted(d for d in dirs if d not in _IGNORED_SCAN_DIRS)
            for fname in files:
                total_files += 1
                if total_files > self.config.graph_max_total_files:
                    return (
                        WorkspaceGraphCheck(
                            eligible=False,
                            status="skipped_too_large",
                            reason=(
                                f"Skipped AST indexing: workspace exceeds {self.config.graph_max_total_files:,} files."
                            ),
                            code_files=len(code_mtimes),
                            total_files=total_files,
                        ),
                        {},
                    )
                fpath = Path(root) / fname
                ext = fpath.suffix.lower()
                if ext in CODE_EXTENSIONS:
                    if ext in _PRIMARY_CODE_EXTENSIONS:
                        primary_code_count += 1
                    if len(code_mtimes) + 1 > self.config.graph_max_code_files:
                        return (
                            WorkspaceGraphCheck(
                                eligible=False,
                                status="skipped_too_large",
                                reason=(
                                    f"Skipped AST indexing: code files exceed {self.config.graph_max_code_files:,} cap."
                                ),
                                code_files=len(code_mtimes),
                                total_files=total_files,
                            ),
                            {},
                        )
                    try:
                        st = fpath.stat()
                    except OSError:
                        continue
                    rel = fpath.relative_to(ws).as_posix()
                    code_mtimes[rel] = st.st_mtime
                    if st.st_mtime > newest_mtime:
                        newest_mtime = st.st_mtime

        if primary_code_count == 0:
            return (
                WorkspaceGraphCheck(
                    eligible=False,
                    status="skipped_non_code",
                    reason=f"Skipped AST indexing: no primary source code files in `{ws}`.",
                    code_files=len(code_mtimes),
                    total_files=total_files,
                ),
                {},
            )

        return (
            WorkspaceGraphCheck(
                eligible=True,
                status="codebase",
                reason="Code repository verified for zero-token Tree-sitter AST indexing.",
                code_files=len(code_mtimes),
                total_files=total_files,
                newest_code_mtime=newest_mtime,
            ),
            code_mtimes,
        )

    def _manifest_delta(
        self, ws_root: Path, code_mtimes: dict[str, float]
    ) -> tuple[bool, bool]:
        """Return `(has_changes, has_deletions)` compared against `graphify-out/manifest.json`."""
        manifest_path = ws_root / "graphify-out" / "manifest.json"
        if not manifest_path.exists():
            return True, False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True, False
        if not isinstance(manifest, dict):
            return True, False

        manifest_keys = set(manifest.keys())
        disk_keys = set(code_mtimes.keys())
        deleted = bool(manifest_keys - disk_keys)
        if deleted or (disk_keys - manifest_keys):
            return True, deleted

        for rel, disk_mtime in code_mtimes.items():
            entry = manifest.get(rel)
            if not isinstance(entry, dict):
                return True, False
            prev_mtime = float(entry.get("mtime", -1.0))
            if abs(disk_mtime - prev_mtime) > 1e-3:
                return True, False
        return False, False

    async def ensure_graph(
        self, workspace_root: Path | str, *, force: bool = False
    ) -> GraphBuildResult:
        """Build or incrementally refresh `graphify-out/graph.json` with 0 LLM tokens."""
        ws = Path(workspace_root).expanduser().resolve()
        async with self._get_lock(ws):
            t0 = time.perf_counter()
            check, code_mtimes = await asyncio.to_thread(self.inspect_workspace, ws)
            graph_path = ws / "graphify-out" / "graph.json"

            if not check.eligible:
                return GraphBuildResult(
                    ok=False,
                    status="skipped",
                    message=check.reason,
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

            graph_exists = graph_path.exists()
            has_changes, has_deletions = self._manifest_delta(ws, code_mtimes)

            if graph_exists and not force and not has_changes:
                loaded = self._load_graph_cached(ws)
                return GraphBuildResult(
                    ok=True,
                    status="fresh",
                    message="AST graph is already up to date.",
                    nodes_count=len(loaded.nodes_by_id) if loaded else 0,
                    edges_count=(loaded.nx_graph.number_of_edges() if loaded else 0),
                    communities_count=(loaded.communities_count if loaded else 0),
                    graph_path=str(graph_path),
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

            now_mono = time.monotonic()
            last_mono = self._last_build_monotonic.get(ws, 0.0)
            if (
                graph_exists
                and not force
                and (now_mono - last_mono) < self.config.graph_refresh_debounce_s
            ):
                loaded = self._load_graph_cached(ws)
                return GraphBuildResult(
                    ok=True,
                    status="fresh",
                    message="AST refresh debounced; serving recent graph.",
                    nodes_count=len(loaded.nodes_by_id) if loaded else 0,
                    edges_count=(loaded.nx_graph.number_of_edges() if loaded else 0),
                    communities_count=(loaded.communities_count if loaded else 0),
                    graph_path=str(graph_path),
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

            # Ensure .harness/.gitignore and graphify-out/.gitignore exist so generated
            # index files stay invisible to git status and benchmark graders.
            gitignore = ws / ".harness" / ".gitignore"
            if gitignore.parent.exists() and not gitignore.exists():
                gitignore.write_text("*\n", encoding="utf-8")
            graph_ignore = ws / "graphify-out" / ".gitignore"
            graph_ignore.parent.mkdir(parents=True, exist_ok=True)
            if not graph_ignore.exists():
                graph_ignore.write_text(
                    "# Auto-generated by harnassLLM: keep local AST index out of git\n*\n",
                    encoding="utf-8",
                )

            use_force = force or has_deletions or not graph_exists
            use_incremental = graph_exists and not use_force

            async def _run_rebuild_subprocess(incremental: bool, force_flag: bool) -> tuple[bool, str]:
                proc = await asyncio.create_subprocess_exec(
                    *build_map.command(ws, incremental=incremental, force=force_flag),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
                    return False, "Graphify AST extraction timed out after 60s."
                err_msg = stderr.decode("utf-8", errors="replace").strip()
                return proc.returncode == 0, err_msg

            try:
                ok, sub_err = await _run_rebuild_subprocess(use_incremental, use_force)
                if not ok and not use_force:
                    ok, sub_err = await _run_rebuild_subprocess(False, True)
            except Exception as exc:
                return GraphBuildResult(
                    ok=False,
                    status="error",
                    message=f"Graphify AST extraction error: {exc}",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

            if not ok or not graph_path.exists():
                detail = f" ({sub_err})" if sub_err else ""
                return GraphBuildResult(
                    ok=False,
                    status="error",
                    message=f"Graphify AST rebuild did not produce `graphify-out/graph.json`{detail}.",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

            self._last_build_monotonic[ws] = time.monotonic()
            self._cache.pop(ws, None)
            loaded = self._load_graph_cached(ws)
            status: Literal["built", "updated"] = "updated" if graph_exists else "built"
            return GraphBuildResult(
                ok=True,
                status=status,
                message=(
                    f"AST graph {status}: {len(loaded.nodes_by_id) if loaded else 0} nodes, "
                    f"{loaded.nx_graph.number_of_edges() if loaded else 0} edges."
                ),
                nodes_count=len(loaded.nodes_by_id) if loaded else 0,
                edges_count=(loaded.nx_graph.number_of_edges() if loaded else 0),
                communities_count=(loaded.communities_count if loaded else 0),
                graph_path=str(graph_path),
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

    def map_view(self, workspace_root: Path | str, *, most_files: int = 12, most_parts: int = 10) -> MapView:
        """Boil the graph down to a picture that can be read at a glance."""
        graph = self._load_graph_cached(Path(workspace_root))
        if graph is None:
            return MapView()
        nodes = graph.nodes_by_id
        file_of = {nid: str(n.get("source_file") or "") for nid, n in nodes.items()}
        # Files are nodes as well, and hold their parts
        part_ids = [nid for nid, n in nodes.items() if file_of[nid] and str(n.get("label")) != Path(file_of[nid]).name]
        parts = Counter(file_of[nid] for nid in part_ids)
        between: Counter[tuple[str, str]] = Counter()
        users: dict[str, set[str]] = {}
        for link in (lk for links in graph.outbound.values() for lk in links):
            if str(link.get("relation")) not in _USES:
                continue
            source, target = str(link.get("source")), str(link.get("target"))
            users.setdefault(target, set()).add(source)
            ends = file_of.get(source, ""), file_of.get(target, "")
            if all(ends) and ends[0] != ends[1]:
                between[ends] += 1
        taken: Counter[tuple[str, str]] = Counter()
        for source, target, name in _uses_without_import(Path(workspace_root)):
            between[(source, target)] += 1
            taken[(target, name)] += 1
            for path in (source, target):
                parts.setdefault(path, 0)
        linked = Counter[str]()
        for (source, target), times in between.items():
            linked[source] += times
            linked[target] += times
        every = {f for f in file_of.values() if f} | {f for ends in between for f in ends}
        shown = sorted(every, key=lambda f: (-linked[f], -parts[f], f))[:most_files]
        best: list[MapPart] = []
        for path in shown:
            text = _text_of(Path(workspace_root) / path)
            mine = []
            for nid in (nid for nid in part_ids if file_of[nid] == path):
                name = str(nodes[nid].get("label") or nid)
                plain = name.removesuffix("()").rpartition(".")[2]
                used = len(users.get(nid, ())) + taken[(path, plain)]
                if not used and len(re.findall(rf"(?<![\w$]){re.escape(plain)}(?![\w$])", text)) > 1:
                    used = 1  # by the file itself, outside of its functions, where the graph does not look
                line = re.search(r"\d+", str(nodes[nid].get("source_location") or ""))
                mine.append(MapPart(name=name, file=path, line=int(line[0]) if line else None, used=used))
            best += sorted(mine, key=lambda part: -part.used)[:most_parts]
        return MapView(
            files=[MapFile(path=f, parts=parts[f]) for f in shown],
            links=[MapLink(source=s, target=t, times=n) for (s, t), n in between.most_common() if s in shown and t in shown],
            parts=sorted(best, key=lambda p: -p.used),
            more_files=len(every) - len(shown),
        )

    def _load_graph_cached(self, ws_root: Path) -> _LoadedGraph | None:
        graph_path = ws_root / "graphify-out" / "graph.json"
        if not graph_path.exists():
            return None
        try:
            mtime = graph_path.stat().st_mtime
        except OSError:
            return None

        cached = self._cache.get(ws_root)
        if cached is not None and cached.mtime == mtime:
            return cached

        raw = json.loads(graph_path.read_text(encoding="utf-8"))
        edges_key = "links" if "links" in raw else "edges"
        nx_graph = nx.readwrite.json_graph.node_link_graph(raw, edges=edges_key)

        nodes_by_id: dict[str, dict[str, Any]] = {}
        communities: set[Any] = set()
        for n in raw.get("nodes") or []:
            nid = str(n.get("id", ""))
            if not nid:
                continue
            nodes_by_id[nid] = n
            if n.get("community") is not None:
                communities.add(n["community"])

        outbound: dict[str, list[dict[str, Any]]] = {}
        inbound: dict[str, list[dict[str, Any]]] = {}
        for link in raw.get(edges_key) or []:
            src = str(link.get("source", ""))
            dst = str(link.get("target", ""))
            if src:
                outbound.setdefault(src, []).append(link)
            if dst:
                inbound.setdefault(dst, []).append(link)

        loaded = _LoadedGraph(
            mtime=mtime,
            raw=raw,
            nx_graph=nx_graph,
            nodes_by_id=nodes_by_id,
            outbound=outbound,
            inbound=inbound,
            communities_count=len(communities),
        )
        self._cache[ws_root] = loaded
        return loaded

    def _resolve_nodes(
        self, graph: _LoadedGraph, query: str, *, limit: int = 8
    ) -> list[str]:
        """Rank node IDs matching a symbol name, `file:symbol`, id, or keyword."""
        q = query.strip()
        if not q:
            return []
        q_lower = q.lower()
        file_filter: str | None = None
        sym_q = q_lower
        if ":" in q_lower and not q_lower.startswith(":"):
            cand_file, cand_sym = q_lower.split(":", 1)
            if "." in cand_file:
                file_filter = cand_file
                sym_q = cand_sym.strip()

        sym_bare = _strip_parens(sym_q)
        tokens = [t for t in re.split(r"[\s_/.\-:()]+", sym_bare) if t]

        scored: list[tuple[int, str]] = []
        for nid, node in graph.nodes_by_id.items():
            src_file = str(node.get("source_file") or "").lower()
            if file_filter and file_filter not in src_file:
                continue
            label = str(node.get("label") or nid).lower()
            label_bare = _strip_parens(label).lstrip(".")
            norm = _strip_parens(str(node.get("norm_label") or "")).lower().lstrip(".")
            nid_low = nid.lower()
            comm = str(node.get("community_name") or "").lower()

            score = 0
            if nid_low == sym_q or label == sym_q:
                score = 120
            elif label_bare == sym_bare or norm == sym_bare:
                score = 105
            elif sym_bare and sym_bare in (label_bare, nid_low):
                score = 80
            elif sym_bare and (sym_bare in label_bare or sym_bare in src_file):
                score = 60
            else:
                hay = f"{nid_low} {label_bare} {src_file} {comm}"
                matched = sum(1 for tok in tokens if tok in hay)
                if matched:
                    score = matched * 20

            if score > 0:
                deg = len(graph.outbound.get(nid, ())) + len(graph.inbound.get(nid, ()))
                scored.append((score * 100 + min(deg, 99), nid))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [nid for _, nid in scored[:limit]]

    def _format_edge_line(
        self, graph: _LoadedGraph, link: dict[str, Any], *, reverse: bool = False
    ) -> str:
        src = str(link.get("source", ""))
        dst = str(link.get("target", ""))
        rel = str(link.get("relation") or "related")
        src_node = graph.nodes_by_id.get(src, {})
        dst_node = graph.nodes_by_id.get(dst, {})
        src_lbl = src_node.get("label") or src
        dst_lbl = dst_node.get("label") or dst
        src_loc = _loc_str(src_node)
        dst_loc = _loc_str(dst_node)
        loc = f"{link.get('source_file', '')}:{link.get('source_location', '')}".strip(":")
        if reverse:
            loc_part = f" [{loc}]" if loc and loc != src_loc else ""
            return f"  <-({rel})- `{src_lbl}` @ {src_loc}{loc_part}"
        loc_part = f" [{loc}]" if loc and loc != dst_loc else ""
        return f"  --({rel})-> `{dst_lbl}` @ {dst_loc}{loc_part}"

    def _mode_overview(self, graph: _LoadedGraph) -> str:
        nodes_cnt = len(graph.nodes_by_id)
        edges_cnt = graph.nx_graph.number_of_edges()
        lines = [
            f"# AST Graph Overview ({nodes_cnt} nodes, {edges_cnt} edges, {graph.communities_count} communities)",
            "",
            "## Top Hubs",
        ]
        gods = graphify_god_nodes(graph.nx_graph, top_n=8)
        if not gods:
            lines.append("- (no connected non-file hubs yet)")
        for idx, g in enumerate(gods, start=1):
            node = graph.nodes_by_id.get(str(g["id"]), {})
            lines.append(
                f"{idx}. `{g['label']}` ({g['degree']} links) — {_loc_str(node)}"
            )

        file_counts: dict[str, int] = {}
        for node in graph.nodes_by_id.values():
            sf = str(node.get("source_file") or "")
            if sf:
                file_counts[sf] = file_counts.get(sf, 0) + 1
        top_files = sorted(file_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        if top_files:
            lines.extend(["", "## Key Indexed Files"])
            for sf, cnt in top_files:
                lines.append(f"- `{sf}` ({cnt} symbols)")

        cross_edges: list[str] = []
        seen_pairs: set[tuple[str, str, str]] = set()
        for links in graph.outbound.values():
            for lk in links:
                rel = str(lk.get("relation") or "")
                if rel not in ("calls", "imports", "imports_from", "inherits"):
                    continue
                s_id = str(lk.get("source", ""))
                t_id = str(lk.get("target", ""))
                s_file = str(graph.nodes_by_id.get(s_id, {}).get("source_file") or "")
                t_file = str(graph.nodes_by_id.get(t_id, {}).get("source_file") or "")
                if s_file and t_file and s_file != t_file:
                    key = (s_id, rel, t_id)
                    if key not in seen_pairs:
                        seen_pairs.add(key)
                        s_lbl = graph.nodes_by_id.get(s_id, {}).get("label") or s_id
                        t_lbl = graph.nodes_by_id.get(t_id, {}).get("label") or t_id
                        cross_edges.append(f"- `{s_lbl}` ({s_file}) --{rel}--> `{t_lbl}` ({t_file})")
                        if len(cross_edges) >= 10:
                            break
            if len(cross_edges) >= 10:
                break
        if cross_edges:
            lines.extend(["", "## Cross-File Links", *cross_edges])

        return _bound_lines(lines)

    def _mode_stats(self, graph: _LoadedGraph) -> str:
        rel_counts: dict[str, int] = {}
        ft_counts: dict[str, int] = {}
        for n in graph.nodes_by_id.values():
            ft = str(n.get("file_type") or "unknown")
            ft_counts[ft] = ft_counts.get(ft, 0) + 1
        for links in graph.outbound.values():
            for lk in links:
                r = str(lk.get("relation") or "related")
                rel_counts[r] = rel_counts.get(r, 0) + 1

        lines = [
            f"Nodes: {len(graph.nodes_by_id)} | Edges: {graph.nx_graph.number_of_edges()} | Communities: {graph.communities_count}",
            "Node types: " + ", ".join(f"{k}={v}" for k, v in sorted(ft_counts.items())),
            "Edge relations: "
            + ", ".join(
                f"{k}={v}" for k, v in sorted(rel_counts.items(), key=lambda kv: -kv[1])
            ),
        ]
        return _bound_lines(lines)

    def _mode_god_nodes(self, graph: _LoadedGraph) -> str:
        gods = graphify_god_nodes(graph.nx_graph, top_n=12)
        if not gods:
            return "(no architectural hub nodes found in graph)"
        lines = ["# Top God Nodes"]
        for i, g in enumerate(gods, start=1):
            node = graph.nodes_by_id.get(str(g["id"]), {})
            lines.append(
                f"{i}. `{g['label']}` (deg={g['degree']}) @ {_loc_str(node)}"
            )
        return _bound_lines(lines)

    def _mode_query(self, graph: _LoadedGraph, target: str, depth: int) -> str:
        if not target:
            return "Missing `target` query string for mode='query'."
        seeds = self._resolve_nodes(graph, target, limit=5)
        if not seeds:
            return f"No AST graph nodes matched `{target}`. Try broader terms, or search."

        visited: dict[str, int] = {s: 0 for s in seeds}
        frontier = list(seeds)
        collected_edges: list[str] = []
        seen_edge_keys: set[tuple[str, str, str]] = set()

        for hop in range(1, min(depth, 3) + 1):
            next_frontier: list[str] = []
            for nid in frontier:
                for lk in graph.outbound.get(nid, ()):
                    dst = str(lk.get("target", ""))
                    rel = str(lk.get("relation") or "")
                    ek = (nid, rel, dst)
                    if ek not in seen_edge_keys and dst in graph.nodes_by_id:
                        seen_edge_keys.add(ek)
                        s_lbl = graph.nodes_by_id[nid].get("label") or nid
                        d_lbl = graph.nodes_by_id[dst].get("label") or dst
                        collected_edges.append(
                            f"- `{s_lbl}` --{rel}--> `{d_lbl}` (@ {_loc_str(graph.nodes_by_id[dst])})"
                        )
                    if dst in graph.nodes_by_id and dst not in visited:
                        visited[dst] = hop
                        next_frontier.append(dst)
                for lk in graph.inbound.get(nid, ()):
                    src = str(lk.get("source", ""))
                    rel = str(lk.get("relation") or "")
                    ek = (src, rel, nid)
                    if ek not in seen_edge_keys and src in graph.nodes_by_id:
                        seen_edge_keys.add(ek)
                        s_lbl = graph.nodes_by_id[src].get("label") or src
                        d_lbl = graph.nodes_by_id[nid].get("label") or nid
                        collected_edges.append(
                            f"- `{s_lbl}` (@ {_loc_str(graph.nodes_by_id[src])}) --{rel}--> `{d_lbl}`"
                        )
                    if src in graph.nodes_by_id and src not in visited:
                        visited[src] = hop
                        next_frontier.append(src)
                if len(visited) >= 30 or len(collected_edges) >= 35:
                    break
            frontier = next_frontier
            if not frontier or len(visited) >= 30:
                break

        lines = [f"# Query `{target}` ({len(seeds)} seed matches, depth={depth})"]
        for nid in sorted(visited, key=lambda x: visited[x])[:20]:
            node = graph.nodes_by_id[nid]
            lines.append(
                f"- [h{visited[nid]}] `{node.get('label', nid)}` @ {_loc_str(node)}"
            )
        if collected_edges:
            lines.extend(["", "## Connections", *collected_edges[:30]])
        return _bound_lines(lines)

    def _mode_node(self, graph: _LoadedGraph, target: str) -> str:
        if not target:
            return "Missing `target` symbol/node name for mode='node'."
        matches = self._resolve_nodes(graph, target, limit=3)
        if not matches:
            return f"Node `{target}` not found in AST graph."

        lines: list[str] = []
        for nid in matches:
            node = graph.nodes_by_id[nid]
            comm = node.get("community_name") or node.get("community") or "-"
            lines.append(
                f"## `{node.get('label', nid)}` @ {_loc_str(node)} | comm={comm}"
            )
            out_links = graph.outbound.get(nid, [])
            in_links = graph.inbound.get(nid, [])
            for lk in out_links[:15]:
                lines.append(self._format_edge_line(graph, lk, reverse=False))
            for lk in in_links[:15]:
                lines.append(self._format_edge_line(graph, lk, reverse=True))
            if not out_links and not in_links:
                lines.append("  (isolated node)")
        return _bound_lines(lines)

    def _mode_neighbors(self, graph: _LoadedGraph, target: str, depth: int) -> str:
        if not target:
            return "Missing `target` symbol/file for mode='neighbors'."
        seeds = self._resolve_nodes(graph, target, limit=6)
        if not seeds:
            return f"No AST node or file matched `{target}`."

        lines = [f"# Neighbors of `{target}` (depth={depth})"]
        visited = set(seeds)
        frontier = list(seeds)
        for s in seeds[:3]:
            node = graph.nodes_by_id[s]
            lines.append(f"- Seed `{node.get('label', s)}` @ {_loc_str(node)}")

        for hop in range(1, min(depth, 3) + 1):
            next_frontier: list[str] = []
            hop_lines: list[str] = []
            for nid in frontier:
                for lk in graph.outbound.get(nid, ()):
                    dst = str(lk.get("target", ""))
                    if dst in graph.nodes_by_id and dst not in visited:
                        visited.add(dst)
                        next_frontier.append(dst)
                        hop_lines.append(
                            f"- {self._format_edge_line(graph, lk, reverse=False).strip()}"
                        )
                for lk in graph.inbound.get(nid, ()):
                    src = str(lk.get("source", ""))
                    if src in graph.nodes_by_id and src not in visited:
                        visited.add(src)
                        next_frontier.append(src)
                        hop_lines.append(
                            f"- {self._format_edge_line(graph, lk, reverse=True).strip()}"
                        )
            if hop_lines:
                lines.extend([f"## Hop {hop}", *hop_lines[:25]])
            frontier = next_frontier
            if not frontier or len(lines) >= 75:
                break
        return _bound_lines(lines)

    def _mode_path(
        self, graph: _LoadedGraph, target: str, tc_args: dict[str, Any]
    ) -> str:
        pair = _parse_path_endpoints(target, tc_args)
        if pair is None:
            return "Pass two nodes in `target` as `'source -> destination'` for mode='path'."
        src_q, dst_q = pair
        src_cands = self._resolve_nodes(graph, src_q, limit=3)
        dst_cands = self._resolve_nodes(graph, dst_q, limit=3)
        if not src_cands or not dst_cands:
            return f"Could not resolve both endpoints (`{src_q}` -> `{dst_q}`) in AST graph."

        digraph = nx.DiGraph()
        for nid in graph.nodes_by_id:
            digraph.add_node(nid)
        for src, links in graph.outbound.items():
            for lk in links:
                dst = str(lk.get("target", ""))
                if dst in graph.nodes_by_id:
                    digraph.add_edge(src, dst, relation=lk.get("relation", "related"))

        best_path: list[str] | None = None
        directed_match = True
        for s in src_cands:
            for d in dst_cands:
                try:
                    best_path = nx.shortest_path(digraph, s, d)
                    break
                except (nx.NetworkXNoPath, nx.NodeNotFound):
                    continue
            if best_path:
                break

        if best_path is None:
            directed_match = False
            for s in src_cands:
                for d in dst_cands:
                    try:
                        best_path = nx.shortest_path(graph.nx_graph, s, d)
                        break
                    except (nx.NetworkXNoPath, nx.NodeNotFound):
                        continue
                if best_path:
                    break

        if not best_path:
            return f"No structural path found between `{src_q}` and `{dst_q}`."

        kind = "Directed" if directed_match else "Undirected"
        lines = [f"# {kind} Path ({len(best_path) - 1} hops): `{src_q}` -> `{dst_q}`"]
        for i, nid in enumerate(best_path):
            node = graph.nodes_by_id.get(nid, {})
            lines.append(f"{i + 1}. `{node.get('label', nid)}` @ {_loc_str(node)}")
            if i + 1 < len(best_path):
                nxt = best_path[i + 1]
                rel = next(
                    (
                        str(lk.get("relation") or "related")
                        for lk in graph.outbound.get(nid, ())
                        if str(lk.get("target", "")) == nxt
                    ),
                    next(
                        (
                            str(lk.get("relation") or "related")
                            for lk in graph.inbound.get(nid, ())
                            if str(lk.get("source", "")) == nxt
                        ),
                        "connected",
                    ),
                )
                lines.append(f"     --({rel})-->")
        return _bound_lines(lines)

    async def graph_query(
        self, session: SessionInfo, tc: ToolCall
    ) -> ToolExecutionResult:
        """Execute unified `graph_query` against local Graphify AST `graph.json`."""
        ws = Path(session.workspace_root).expanduser().resolve()
        target = str(tc.argument("query", "target") or "").strip()
        mode = str(tc.argument("mode") or "").strip().lower()
        usual_depth = 1
        if not mode:  # today's tool has only the query, which says enough
            mode = "path" if "->" in target else "query" if target else "overview"
            usual_depth = 2
        try:
            depth = max(1, min(4, int(tc.arguments.get("depth") or usual_depth)))
        except (TypeError, ValueError):
            depth = usual_depth

        graph_path = ws / "graphify-out" / "graph.json"
        build_res = await self.ensure_graph(ws)
        # An installed language server knows exactly where a name is defined, its type and who uses it
        from harnass.engine.retrieval import code_index  # here, because it loads this module

        exact = await code_index(ws, self.config, graph_manager=self).about_name(target) if mode == "query" else ""
        if exact and not graph_path.exists():
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=exact)
        if not graph_path.exists():
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=(
                    f"{build_res.message} Use search and read instead."
                ),
            )

        graph = self._load_graph_cached(ws)
        if graph is None:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="The map cannot be read. Use search and read instead.",
            )

        if mode == "overview":
            text = self._mode_overview(graph)
        elif mode == "stats":
            text = self._mode_stats(graph)
        elif mode == "god_nodes":
            text = self._mode_god_nodes(graph)
        elif mode == "query":
            text = self._mode_query(graph, target, depth)
            text = f"{exact}\n\n{text}" if exact else text
        elif mode == "node":
            text = self._mode_node(graph, target)
        elif mode == "neighbors":
            text = self._mode_neighbors(graph, target, depth)
        elif mode == "path":
            text = self._mode_path(graph, target, tc.arguments)
        else:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=(
                    f"Unsupported graph_query mode `{mode}`. Expected one of: "
                    "overview, query, node, neighbors, path, god_nodes, stats."
                ),
            )

        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output=text,
        )
