"""Shared workspace tool bundle (FS, PTY, Graphify AST, Web, MCP) and AgentLoop wiring."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from harnass.config import HarnessConfig, TerminalMode
from harnass.engine import explore as explore_module
from harnass.engine.agent_policy import may_use_llm_agents
from harnass.engine.answer_tests import BENCHMARK_SECONDS, AnswerTests
from harnass.engine.explore import ExploreStepCallback, run_explore
from harnass.engine.extra_tools import EXTRA_TOOLS
from harnass.engine.finish_checks import FinishChecks
from harnass.engine.loop import AgentLoop
from harnass.engine.retrieval import close_indexes
from harnass.engine.session_start import SessionStart
from harnass.models import Attachment, SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import ApprovalCallback, PermissionManager
from harnass.runtime.browser_runtime import BrowserRuntime
from harnass.runtime.dev_servers import DevServerManager
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.browser import BrowserTools
from harnass.tools.data_sandbox import run_analysis
from harnass.tools.exit_codes import said_no
from harnass.tools.fs import FileSystemTools
from harnass.tools.graph import GraphManager
from harnass.tools.mcp_servers import McpServers
from harnass.tools.pty_runner import PtyTerminalRunner
from harnass.tools.snapshots import SnapshotManager
from harnass.tools import written_files
from harnass.tools.web import WebTools
from harnass.tools.written_files import FileWatch


@dataclass
class WorkspaceTools:
    """Workspace-scoped snapshot, FS, PTY runner, and Web tool instances."""

    layout: WorkspaceLayout
    snapshots: SnapshotManager
    fs_tools: FileSystemTools
    pty_runner: PtyTerminalRunner
    web_tools: WebTools


@dataclass
class Phase2ToolBundle:
    """Manages shared permissions, AST graph manager, and per-workspace tool instances."""

    config: HarnessConfig
    permissions: PermissionManager
    graph_manager: GraphManager
    mcp: McpServers
    dev_servers: DevServerManager
    browser_runtime: BrowserRuntime
    store: SessionStore | None = None
    browsers: BrowserTools = field(default_factory=BrowserTools)
    _by_workspace: dict[Path, WorkspaceTools] = field(default_factory=dict)

    async def initialize(self) -> None:
        """Initialize backing SQLite permission rule store."""
        await self.permissions.initialize()

    async def close(self) -> None:
        """End browsers, dev servers, MCP servers and the reading for the code search, and close the store of the rules."""
        await asyncio.to_thread(close_indexes)
        await self.browsers.close_all()
        await self.browser_runtime.close()
        await self.dev_servers.close_all()
        await self.mcp.close()
        await self.permissions.close()

    def for_workspace(self, workspace_root: str | Path) -> WorkspaceTools:
        """Return (and cache) SnapshotManager, FS, PTY, and Web tools for workspace."""
        ws = Path(workspace_root).expanduser().resolve()
        existing = self._by_workspace.get(ws)
        if existing is not None:
            return existing

        ws_layout = WorkspaceLayout(ws, self.config.global_config_dir)
        ws_layout.ensure_initialized()
        snapshots = SnapshotManager(ws_layout)
        fs_tools = FileSystemTools(
            config=self.config,
            permissions=self.permissions,
            snapshots=snapshots,
            store=self.store,
        )
        pty_runner = PtyTerminalRunner(
            config=self.config,
            layout=ws_layout,
            permissions=self.permissions,
        )
        web_tools = WebTools(
            config=self.config,
            layout=ws_layout,
            permissions=self.permissions,
        )
        tools = WorkspaceTools(
            layout=ws_layout,
            snapshots=snapshots,
            fs_tools=fs_tools,
            pty_runner=pty_runner,
            web_tools=web_tools,
        )
        self._by_workspace[ws] = tools
        return tools


def build_phase2_bundle(
    config: HarnessConfig,
    layout: WorkspaceLayout,
    *,
    store: SessionStore | None = None,
    approval_callback: ApprovalCallback | None = None,
    auto_allow_workspace_reads: bool = True,
    auto_allow_workspace_edits: bool = False,
) -> Phase2ToolBundle:
    """Construct the canonical permissions, AST graph, and workspace tool bundle."""
    permissions = PermissionManager(
        layout.global_config_dir / "permissions.db",
        approval_callback=approval_callback,
        auto_allow_workspace_reads=auto_allow_workspace_reads,
        auto_allow_workspace_edits=auto_allow_workspace_edits,
    )
    graph_manager = GraphManager(config)
    dev_servers = DevServerManager(config, permissions)
    return Phase2ToolBundle(
        config=config,
        permissions=permissions,
        graph_manager=graph_manager,
        mcp=McpServers(layout.global_config_dir, permissions),
        dev_servers=dev_servers,
        browser_runtime=BrowserRuntime(layout.global_config_dir),
        store=store,
        browsers=BrowserTools(
            dev_servers.ports_for, own_port=dev_servers.newest_port, enabled=lambda: config.browser_tool, gpu=lambda: config.browser_gpu
        ),
    )


def _look_at_written_files(watch: FileWatch, res: ToolExecutionResult) -> None:
    """Note the code files a command wrote, and add to its result what is wrong with them."""
    written = watch.written()
    res.files = [path.relative_to(watch.root).as_posix() for path in written]
    if note := written_files.note_for(written, watch.root):
        res.output = f"{res.output}\n{note}".strip()


async def files_of(store: SessionStore, session: SessionInfo) -> list[Attachment]:
    """Return the files of a chat: those sent with its messages, and those of its space."""
    rows = await store.get_all_messages(session.id, include_archived=True)
    shared = await store.list_space_documents(session.space_id) if session.space_id else []
    return [
        *(file for row in rows for file in row.message.attachments),
        *(
            Attachment(
                id=str(d["id"]),
                name=str(d.get("filename") or "file"),
                kind="document",
                mime=str(d.get("mime") or ""),
                size=int(str(d.get("size") or 0)),
                path=str(d.get("path") or ""),
            )
            for d in shared
        ),
    ]


def attach_phase2_tools(
    loop: AgentLoop,
    session_or_getter: SessionInfo | Callable[[], SessionInfo],
    bundle: Phase2ToolBundle,
    store: SessionStore,
    *,
    cancel_event: asyncio.Event | None = None,
    on_terminal_output: Callable[[str], Awaitable[None]] | None = None,
    on_explore_step: ExploreStepCallback | None = None,
    terminal_mode: TerminalMode | None = None,
) -> None:
    """Register all Phase 2 & Phase 3 workspace tools cleanly on an AgentLoop.

    With `terminal_mode`, the tools follow it in place of what the session allows.
    """
    if bundle.store is None:
        bundle.store = store
        for ws_tools in bundle._by_workspace.values():
            ws_tools.fs_tools.store = store

    async def get_session() -> SessionInfo:
        """Return the session as it is now. The user may just have changed what is allowed."""
        known = session_or_getter() if callable(session_or_getter) else session_or_getter
        current = await store.get_session(known.id) or known
        if terminal_mode is not None:
            return current.model_copy(update={"terminal_mode": terminal_mode})
        return current

    last_snap_id = 0

    async def _next_snapshot_step(sess: SessionInfo, tools: WorkspaceTools) -> int:
        nonlocal last_snap_id
        db_next = await store.next_step_number(sess.id)
        existing_snaps = tools.snapshots.list_snapshots(sess.id)
        snap_next = (existing_snaps[-1].step_id + 1) if existing_snaps else 1
        chosen = max(db_next, snap_next, last_snap_id + 1)
        last_snap_id = chosen
        return chosen

    async def _fs_read(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        tools = bundle.for_workspace(sess.workspace_root)
        return await tools.fs_tools.fs_read(sess, tc)

    async def _fs_search(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        tools = bundle.for_workspace(sess.workspace_root)
        return await tools.fs_tools.fs_search(sess, tc)

    async def _fs_edit(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        tools = bundle.for_workspace(sess.workspace_root)
        step_id = await _next_snapshot_step(sess, tools)
        res = await tools.fs_tools.fs_edit(sess, tc, step_id=step_id)
        if res.ok:
            bundle.graph_manager.invalidate(Path(sess.workspace_root))
        return res

    async def _exec_cmd(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        tools = bundle.for_workspace(sess.workspace_root)
        watch = None if sess.chat_only or sess.terminal_mode == TerminalMode.BASIC else FileWatch(tools.layout.workspace_root)
        res = await tools.pty_runner.exec_cmd(
            sess,
            tc,
            cancel_event=cancel_event,
            on_output=on_terminal_output,
        )
        # Only for the model: in the tests of a long job, `grep` that finds nothing is a test that failed
        if not res.ok and (meaning := said_no(str(tc.argument("command") or ""), res.exit_code or 0, res.output)):
            res.ok, res.error, res.output = True, None, f"{res.output}\n{meaning}".strip()
        if watch and res.exit_code is not None:
            await asyncio.to_thread(_look_at_written_files, watch, res)
            if res.files:
                bundle.graph_manager.invalidate(watch.root)
        return res

    async def _graph_query(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        return await bundle.graph_manager.graph_query(sess, tc)

    async def _web(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        tools = bundle.for_workspace(sess.workspace_root)
        return await tools.web_tools.web(sess, tc)

    async def _extra(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        layout = bundle.for_workspace(sess.workspace_root).layout
        tool = next(
            (t for t in SessionStart.of(layout, sess.id).extra_tools if t.name == tc.name),
            None,
        )
        if tool is None:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Unknown extra tool `{tc.name}`.",
            )
        return await bundle.mcp.run(sess, tc, tool, layout)

    async def _analyze(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        ws_layout = bundle.for_workspace(sess.workspace_root).layout
        save_dir = ws_layout.session_paths(sess.id).attachments_dir
        code = str(tc.argument("code") or "")
        # Chat has no choice of permissions, so there the question always comes
        mode = TerminalMode.ADVANCED if sess.chat_only else sess.terminal_mode
        return await run_analysis(
            code,
            attachments=await files_of(store, sess),
            save_dir=save_dir,
            title=str(tc.argument("title") or "Analysis"),
            tool_call_id=tc.id,
            ask=lambda: bundle.permissions.authorize_analysis(sess.id, sess.workspace_root, code, mode),
        )

    async def _server_start(tc: ToolCall) -> ToolExecutionResult:
        return await bundle.dev_servers.tool_start(await get_session(), tc)

    async def _server_logs(tc: ToolCall) -> ToolExecutionResult:
        return await bundle.dev_servers.tool_logs(tc)

    async def _server_stop(tc: ToolCall) -> ToolExecutionResult:
        return await bundle.dev_servers.tool_stop(tc)

    async def _inspect_page(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        save_dir = bundle.for_workspace(sess.workspace_root).layout.session_paths(sess.id).attachments_dir
        return await bundle.dev_servers.tool_inspect(sess, tc, save_dir=save_dir)

    async def _browser(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        save_dir = bundle.for_workspace(sess.workspace_root).layout.session_paths(sess.id).attachments_dir
        bundle.dev_servers.note_chat(sess)
        vision = await bundle.browsers.sees_pictures(sess.active_model_id, loop.adapter.list_models)
        res = await bundle.browsers.run(sess, tc, vision=vision, save_dir=save_dir)
        if cancel_event is not None:
            bundle.browsers.close_on(sess.id, cancel_event)
        return res

    async def _explore(tc: ToolCall) -> ToolExecutionResult:
        sess = await get_session()
        # 0.9.4 phase 11: the Explore helper asks the model only where Multi-Agent Mode allows extra agents
        allowed, why = may_use_llm_agents(loop.config, sess)
        if not allowed:
            return await _explore_without_model(tc, sess, why)
        tools = bundle.for_workspace(sess.workspace_root)
        has_map = SessionStart.of(tools.layout, sess.id).has_map
        res = await run_explore(
            loop.adapter,
            sess,
            question=str(tc.argument("question") or ""),
            scope_path=str(tc.argument("path") or ""),
            fs_tools=tools.fs_tools,
            graph_manager=bundle.graph_manager,
            has_map=has_map,
            config=loop.config,
            cancel_event=cancel_event,
            call_id=tc.id,
            on_step=on_explore_step,
        )
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=res.ok,
            output=res.output,
            error=res.error,
        )

    async def _explore_without_model(tc: ToolCall, sess: SessionInfo, why: str) -> ToolExecutionResult:
        """The Explore of phase 3 that asks no model. Without it, the model is told to look itself."""
        without_model = getattr(explore_module, "_explore_without_model", None)
        if without_model is None:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=f"{why} Use search, map and read instead."
            )
        res = await without_model(
            sess,
            question=str(tc.argument("question") or "").strip(),
            scope_path=str(tc.argument("path") or ""),
            config=loop.config,
            graph_manager=bundle.graph_manager,
            call_id=tc.id,
            on_step=on_explore_step,
        )
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=res.ok, output=res.output, error=res.error)

    loop.register_tool("read", _fs_read)
    loop.register_tool("search", _fs_search)
    loop.register_tool("edit", _fs_edit)
    loop.register_tool("run", _exec_cmd)
    loop.register_tool("map", _graph_query)
    loop.register_tool("explore", _explore)
    loop.register_tool("web", _web)
    loop.register_tool("analyze", _analyze)
    loop.register_tool("server_start", _server_start)
    loop.register_tool("server_logs", _server_logs)
    loop.register_tool("server_stop", _server_stop)
    loop.register_tool("inspect_page", _inspect_page)
    loop.register_tool("browser", _browser)
    loop.has_server = lambda session_id: bool(bundle.dev_servers.list_servers(session_id=session_id))
    loop.register_tool(EXTRA_TOOLS, _extra)


def wire_code_loop(
    loop: AgentLoop,
    session_or_getter: SessionInfo | Callable[[], SessionInfo],
    bundle: Phase2ToolBundle,
    store: SessionStore,
    *,
    cancel_event: asyncio.Event | None = None,
    on_terminal_output: Callable[[str], Awaitable[None]] | None = None,
    on_explore_step: ExploreStepCallback | None = None,
    terminal_mode: TerminalMode | None = None,
    attach_tests: bool = True,
) -> None:
    """Attach all tools and optional AnswerTests through one shared Desktop/CLI wiring path."""
    attach_phase2_tools(
        loop,
        session_or_getter,
        bundle,
        store,
        cancel_event=cancel_event,
        on_terminal_output=on_terminal_output,
        on_explore_step=on_explore_step,
        terminal_mode=terminal_mode,
    )
    if not attach_tests:
        return
    session = session_or_getter() if callable(session_or_getter) else session_or_getter
    if not session.chat_only and session.terminal_mode != TerminalMode.BASIC:
        from harnass.engine.second_look import Reviewer  # it needs the tools, which need this module

        place = bundle.for_workspace(session.workspace_root)
        loop.finish_checks = FinishChecks(loop.config, place.layout, session, cancel_event, browser=bundle.browsers, runtime=bundle.browser_runtime)
        loop.reviewer = Reviewer(place.pty_runner, place.layout, terminal_mode=terminal_mode)
    if loop.config.test_after_answer and not session.chat_only:
        runner = bundle.for_workspace(session.workspace_root).pty_runner
        effective_session = (
            session.model_copy(update={"terminal_mode": terminal_mode})
            if terminal_mode is not None
            else session
        )
        loop.answer_tests = AnswerTests(
            runner,
            effective_session,
            cancel_event or asyncio.Event(),
            timeout_s=BENCHMARK_SECONDS if loop.config.benchmark_mode else 300,
            allow_cold_cargo=loop.config.benchmark_mode,
        )


attach_workspace_tools = attach_phase2_tools
