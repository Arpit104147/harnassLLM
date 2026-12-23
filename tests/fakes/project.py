"""A project folder with a session that has all tools, for tests of what a model can do in it."""

from pathlib import Path

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.engine.loop import AgentLoop
from harnass.models import ToolCall, ToolExecutionResult
from harnass.permissions.broker import ApprovalScope, PermissionDecision, PermissionPromptRequest
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import attach_phase2_tools, build_phase2_bundle


class Project:
    """A project folder and a session with all tools."""

    def __init__(self, folder: Path) -> None:
        self.root = folder / "shop"
        self.root.mkdir()
        self.cfg = HarnessConfig(workspace_root=self.root, global_config_dir=folder / ".global")
        self.layout = WorkspaceLayout(self.root, self.cfg.global_config_dir)
        self.asked: list[PermissionPromptRequest] = []

    async def open(self) -> None:
        self.layout.ensure_initialized()
        self.store = SessionStore(self.layout.sessions_db_path)
        await self.store.initialize()
        self.bundle = build_phase2_bundle(self.cfg, self.layout, store=self.store, approval_callback=self._ask)
        await self.bundle.initialize()
        self.session = await self.store.create_session(
            workspace_root=self.root,
            provider=ProviderType.LM_STUDIO,
            active_model_id="m",
            terminal_mode=TerminalMode.ACCEPT_EDITS,
        )
        self.loop = AgentLoop(config=self.cfg, layout=self.layout, store=self.store, adapter=None)  # type: ignore[arg-type]
        attach_phase2_tools(self.loop, self.session, self.bundle, self.store)

    async def close(self) -> None:
        await self.bundle.close()
        await self.store.close()

    async def _ask(self, request: PermissionPromptRequest) -> PermissionDecision:
        self.asked.append(request)
        return PermissionDecision(allowed=False, scope=ApprovalScope.DENY, reason="Denied by user.")

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    async def call(self, tool: str, **arguments: object) -> ToolExecutionResult:
        return await self.loop._execute_tool(ToolCall(id="c", name=tool, arguments=arguments), False)
