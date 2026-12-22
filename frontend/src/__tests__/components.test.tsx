import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Composer } from "../components/Composer";
import { MarkdownCanvas } from "../components/MarkdownCanvas";
import { SettingsModal } from "../components/Modals";
import { Sidebar } from "../components/Sidebar";
import { PermissionBar, ThoughtAccordion, ToolEventRow, TurnActivityBar } from "../components/ToolEventRow";

describe("MarkdownCanvas & ThoughtAccordion", () => {
  it("renders markdown headings, paragraphs, inline code, and fenced code blocks", () => {
    render(
      <MarkdownCanvas
        content={"## Heading\n\nUse `fs_read` safely.\n\n```ts\nconst ok = true;\n```"}
      />,
    );
    expect(screen.getByText("Heading")).toBeInTheDocument();
    expect(screen.getByText("fs_read")).toBeInTheDocument();
    expect(screen.getByText("const ok = true;")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
  });

  it("toggles collapsed reasoning trace and displays live vs exact think tokens", () => {
    const { rerender } = render(
      <ThoughtAccordion thinking="Inspecting AST neighbors first" durationSec={3} />,
    );
    expect(screen.queryByText("Inspecting AST neighbors first")).not.toBeInTheDocument();
    expect(screen.getByText(/~\d+\s+think tok/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Thought for 3s/i }));
    expect(screen.getByText("Inspecting AST neighbors first")).toBeInTheDocument();

    rerender(
      <ThoughtAccordion
        thinking="Inspecting AST neighbors first"
        durationSec={3}
        thinkingTokens={420}
      />,
    );
    expect(screen.getByText(/420\s+think tok/i)).toBeInTheDocument();
  });
});

describe("ToolEventRow", () => {
  it("renders edit summary, snapshot restore button, and expands output details", () => {
    const onRestore = vi.fn();
    render(
      <ToolEventRow
        item={{
          call: { id: "c1", name: "fs_edit", arguments: { path: "src/app.py" } },
          result: {
            tool_call_id: "c1",
            tool_name: "fs_edit",
            ok: true,
            output: "Edited src/app.py (+2 -1) snapshot=step_7",
            error: null,
          },
        }}
        matchingSnapshot={{
          step_id: 7,
          session_id: "s1",
          target_path: "src/app.py",
          created_new: false,
        }}
        onRestoreSnapshot={onRestore}
      />,
    );

    expect(screen.getByText(/Edited src\/app\.py \(\+2 -1\)/)).toBeInTheDocument();
    const restoreBtn = screen.getByRole("button", { name: /Restore Snapshot/i });
    fireEvent.click(restoreBtn);
    expect(onRestore).toHaveBeenCalledWith(7);

    fireEvent.click(screen.getByText(/Edited src\/app\.py/));
    expect(screen.getByText(/snapshot=step_7/)).toBeInTheDocument();
  });

  it("renders live prompt processing activity indicator with stages, thinking preview, and KV metadata", () => {
    const { rerender } = render(
      <TurnActivityBar
        stage="prefill"
        label="Processing prompt (~3,420 tok · KV Cold) · waiting for model"
        startedAtMs={performance.now() - 4000}
        step={1}
        kvStatus="Cold"
        promptTokens={3420}
      />,
    );
    const bar = screen.getByRole("status", { name: "Model processing status" });
    expect(bar).toHaveTextContent(/Processing prompt \(~3,420 tok/i);
    expect(bar).toHaveTextContent("Step 1");
    expect(bar).toHaveTextContent("KV Cold");
    expect(bar).toHaveTextContent("Prompt Prefill");

    rerender(
      <TurnActivityBar
        stage="thinking"
        label="Thinking (inkling-2-mini)..."
        startedAtMs={performance.now() - 8000}
        step={1}
        kvStatus="Cold"
        thinking={"Line 1\nInspecting schema migrations first"}
      />,
    );
    expect(bar).toHaveTextContent("Inspecting schema migrations first");
  });
});

describe("PermissionBar", () => {
  it("renders diff preview and resolves approval or denial with user note", () => {
    const onResolve = vi.fn();
    render(
      <PermissionBar
        prompt={{
          request_id: "req_42",
          session_id: "s1",
          action: "fs_edit",
          target: "src/main.py",
          summary: "Update return code in src/main.py",
          risk_level: "write",
          diff_preview: "--- a/src/main.py\n+++ b/src/main.py\n@@ -1 +1 @@\n-return 1\n+return 0",
        }}
        onResolve={onResolve}
      />,
    );

    expect(screen.getByText("+return 0")).toBeInTheDocument();
    expect(screen.getByText("-return 1")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Allow Once" }));
    expect(onResolve).toHaveBeenCalledWith("once");

    const noteInput = screen.getByPlaceholderText(/Optional note to agent/i);
    fireEvent.change(noteInput, { target: { value: "Keep exit code 1" } });
    fireEvent.click(screen.getByRole("button", { name: "Deny" }));
    expect(onResolve).toHaveBeenCalledWith("deny", "Keep exit code 1");
  });
});

describe("Composer template-adaptive reasoning controls", () => {
  const baseProps = {
    phase: "IDLE" as const,
    reasoningMode: "fast" as const,
    webEnabled: false,
    terminalMode: "advanced" as const,
    skills: [],
    onFetchWorkspaceFiles: async () => [],
    onToggleWeb: vi.fn(),
    onChangeTerminalMode: vi.fn(),
    onSendMessage: vi.fn(),
    onSlashAction: vi.fn(),
    onStopStream: vi.fn(),
    onOpenPalette: vi.fn(),
  };

  it("renders Thinking and Preserve toggles for binary-template Gemma 4", () => {
    const onChangeLevel = vi.fn();
    const onTogglePreserve = vi.fn();
    render(
      <Composer
        {...baseProps}
        activeModelId="google/gemma-4-26b-a4b-qat"
        activeModelInfo={null}
        reasoningLevel="off"
        preserveThinking={false}
        onChangeReasoningLevel={onChangeLevel}
        onTogglePreserveThinking={onTogglePreserve}
      />,
    );

    const thinkBtn = screen.getByRole("button", { name: /Thinking: OFF/i });
    const preserveBtn = screen.getByRole("button", { name: /Preserve: OFF/i });
    expect(screen.queryByRole("slider", { name: /Reasoning level slider/i })).not.toBeInTheDocument();

    fireEvent.click(thinkBtn);
    expect(onChangeLevel).toHaveBeenCalledWith("on");
    fireEvent.click(preserveBtn);
    expect(onTogglePreserve).toHaveBeenCalled();
  });

  it("renders reasoning slider up to max for Inkling 2 Mini and xhigh for Qwen4", () => {
    const onChangeLevel = vi.fn();
    const { rerender } = render(
      <Composer
        {...baseProps}
        activeModelId="unsloth/inkling-2-mini"
        activeModelInfo={null}
        reasoningLevel="high"
        preserveThinking={true}
        onChangeReasoningLevel={onChangeLevel}
        onTogglePreserveThinking={vi.fn()}
      />,
    );

    expect(screen.getByRole("slider", { name: /Reasoning level slider/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set reasoning level max" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Preserve: ON/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Set reasoning level max" }));
    expect(onChangeLevel).toHaveBeenCalledWith("max");

    rerender(
      <Composer
        {...baseProps}
        activeModelId="qwen/qwen4-35b-a3b"
        activeModelInfo={null}
        reasoningLevel="xhigh"
        preserveThinking={false}
        onChangeReasoningLevel={onChangeLevel}
        onTogglePreserveThinking={vi.fn()}
      />,
    );

    expect(screen.getByRole("button", { name: "Set reasoning level xhigh" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Set reasoning level max" })).not.toBeInTheDocument();
  });

  it("toggles Chat-Only mode and disables terminal/skills clutter while keeping Web control", () => {
    const onToggleChatOnly = vi.fn();
    const { rerender } = render(
      <Composer
        {...baseProps}
        activeModelId="google/gemma-4-26b-a4b-qat"
        activeModelInfo={null}
        reasoningLevel="off"
        preserveThinking={false}
        chatOnly={false}
        onChangeReasoningLevel={vi.fn()}
        onTogglePreserveThinking={vi.fn()}
        onToggleChatOnly={onToggleChatOnly}
      />,
    );

    const chatBtnOff = screen.getByRole("button", { name: /Chat-Only: OFF/i });
    expect(chatBtnOff).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("combobox", { name: /Terminal isolation mode/i })).toBeEnabled();
    fireEvent.click(chatBtnOff);
    expect(onToggleChatOnly).toHaveBeenCalledTimes(1);

    rerender(
      <Composer
        {...baseProps}
        activeModelId="google/gemma-4-26b-a4b-qat"
        activeModelInfo={null}
        reasoningLevel="off"
        preserveThinking={false}
        chatOnly={true}
        onChangeReasoningLevel={vi.fn()}
        onTogglePreserveThinking={vi.fn()}
        onToggleChatOnly={onToggleChatOnly}
      />,
    );

    const chatBtnOn = screen.getByRole("button", { name: /Chat-Only: ON/i });
    expect(chatBtnOn).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByPlaceholderText(/Chat with local model/i)).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: /Terminal isolation mode/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Web: OFF/i })).toBeEnabled();
  });
});

describe("SettingsModal per-project prompts", () => {
  it("loads and saves Agent Project Rules Prompt and Agent Project Brief per workspace", () => {
    const onSaveProjectPrompts = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        open={true}
        settings={null}
        workspaceRoot="/tmp/proj-alpha"
        projectPrompts={{
          workspace_root: "/tmp/proj-alpha",
          project_rules: "Always run pytest.",
          project_brief: "FastAPI service; prefer minimal diffs.",
          rules_path: "/tmp/proj-alpha/.harness/PROJECT_RULES.md",
          brief_path: "/tmp/proj-alpha/.harness/PROJECT_BRIEF.md",
          estimated_tokens: 24,
        }}
        rules={[]}
        preflight={null}
        onRunPreflight={vi.fn()}
        onSaveSettings={vi.fn().mockResolvedValue(undefined)}
        onSaveProjectPrompts={onSaveProjectPrompts}
        onRevokeRule={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getAllByText("/tmp/proj-alpha").length).toBeGreaterThanOrEqual(1);
    const rulesBox = screen.getByLabelText("Agent Project Rules Prompt") as HTMLTextAreaElement;
    const briefBox = screen.getByLabelText("Agent Project Brief") as HTMLTextAreaElement;
    expect(rulesBox.value).toBe("Always run pytest.");
    expect(briefBox.value).toBe("FastAPI service; prefer minimal diffs.");

    fireEvent.change(rulesBox, { target: { value: "Never edit db/migrations/." } });
    fireEvent.change(briefBox, { target: { value: "Billing service." } });
    fireEvent.click(screen.getByRole("button", { name: /Save Project Prompts/i }));

    expect(onSaveProjectPrompts).toHaveBeenCalledWith({
      project_rules: "Never edit db/migrations/.",
      project_brief: "Billing service.",
    });
  });
});

describe("SettingsModal workspace decider, Provider & Local MoE, and Composer", () => {
  it("shows Apply button on modified workspace path and hints Open in browser mode inside Settings", () => {
    const onChangeWorkspace = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        open={true}
        settings={null}
        workspaceRoot="/tmp/proj-one"
        workspaces={["/tmp/proj-one", "/tmp/proj-three"]}
        onChangeWorkspace={onChangeWorkspace}
        onPickFolderDesktop={vi.fn()}
        provider="lmstudio"
        onChangeProvider={vi.fn()}
        models={[]}
        modelsError={null}
        activeModelId="google/gemma-4-26b-a4b-qat"
        onSelectModel={vi.fn()}
        onRefreshModels={vi.fn()}
        rules={[]}
        preflight={null}
        onRunPreflight={vi.fn()}
        onSaveSettings={vi.fn().mockResolvedValue(undefined)}
        onRevokeRule={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    const wsInput = screen.getByLabelText("Workspace path") as HTMLInputElement;
    expect(screen.queryByRole("button", { name: /Apply workspace path/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Open/i }));
    expect(screen.getByText(/Type folder path & press Enter/i)).toBeInTheDocument();

    fireEvent.change(wsInput, { target: { value: "/tmp/proj-two" } });
    const applyBtn = screen.getByRole("button", { name: /Apply workspace path/i });
    fireEvent.click(applyBtn);
    expect(onChangeWorkspace).toHaveBeenCalledWith("/tmp/proj-two");
  });

  it("hides Preset duplicates when engine is connected and renders Load control for On-Disk K2 in Settings", () => {
    const onLoadModel = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        open={true}
        settings={null}
        workspaceRoot="/tmp/proj-one"
        provider="lmstudio"
        onChangeProvider={vi.fn()}
        models={[
          {
            model_id: "unsloth/inkling-2-mini",
            provider: "lmstudio",
            is_loaded: true,
            dialect: "inkling_loop",
            context_length: 24576,
            capability_source: "profile",
            reasoning_ui_mode: "slider",
            reasoning_levels: ["off", "low", "medium", "high", "xhigh", "max"],
            default_reasoning_level: "low",
            supports_preserve_thinking: true,
          },
          {
            model_id: "ifm/k2-horizon-mova-36b-a4b",
            provider: "lmstudio",
            is_loaded: false,
            dialect: "k2_horizon",
            approx_ram_gb: 22.4,
            capability_source: "api",
            reasoning_ui_mode: "slider",
            reasoning_levels: ["low", "medium", "high"],
            default_reasoning_level: "low",
            supports_preserve_thinking: true,
          },
        ]}
        modelsError={null}
        activeModelId="IFM/k2-horizon-mova-36b-a4b"
        onSelectModel={vi.fn()}
        onRefreshModels={vi.fn()}
        onLoadModel={onLoadModel}
        rules={[]}
        preflight={null}
        onRunPreflight={vi.fn()}
        onSaveSettings={vi.fn().mockResolvedValue(undefined)}
        onRevokeRule={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText(/○ On-Disk/i)).toBeInTheDocument();
    expect(screen.getByText(/Effort: low\.\.high · API/i)).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /◇/ })).not.toBeInTheDocument();
    const loadBtn = screen.getByRole("button", { name: /Load in LM Studio/i });
    fireEvent.click(loadBtn);
    expect(onLoadModel).toHaveBeenCalledWith("ifm/k2-horizon-mova-36b-a4b");
  });

  it("shows Unsloth Studio guidance and Settings saved confirmation", async () => {
    const onSaveSettings = vi.fn().mockResolvedValue(undefined);
    render(
      <SettingsModal
        open={true}
        settings={{
          default_provider: "unsloth",
          lmstudio_url: "http://localhost:1234",
          lmstudio_api_key_preview: "lmst...io",
          unsloth_url: "http://127.0.0.1:8888",
          unsloth_api_key_preview: "none",
          prefer_anthropic_endpoint: false,
          soft_token_cap: 10000,
          rollover_floor_tokens: 2800,
        max_output_tokens: 3072,
          checkpoint_floor_tokens: 1500,
          rollover_mode: "auto",
          rollover_keep_recent_turns: 2,
          fs_read_line_cap: 180,
          scratch_line_cap: 100,
          recall_line_cap: 80,
          web_line_cap: 100,
          auto_index_graph: true,
          terminal_mode: "advanced",
          saved_workspaces: ["/tmp/proj-one"],
          settings_path: "/tmp/settings.json",
        }}
        workspaceRoot="/tmp/proj-one"
        provider="unsloth"
        onChangeProvider={vi.fn()}
        models={[]}
        modelsError="Unsloth Studio authentication required (HTTP 401)"
        activeModelId=""
        onSelectModel={vi.fn()}
        onRefreshModels={vi.fn()}
        rules={[]}
        preflight={null}
        onRunPreflight={vi.fn()}
        onSaveSettings={onSaveSettings}
        onRevokeRule={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText(/Connection failed \(Unsloth Studio authentication required/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Configure Unsloth URL & Key/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Save Settings$/i }));
    expect(onSaveSettings).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("Settings saved.")).toBeInTheDocument();
  });

  it("populates Composer text when externalDraft updates", () => {
    render(
      <Composer
        phase="IDLE"
        activeModelId="google/gemma-4-26b-a4b-qat"
        activeModelInfo={null}
        reasoningMode="fast"
        reasoningLevel="off"
        preserveThinking={false}
        webEnabled={false}
        terminalMode="advanced"
        skills={[]}
        externalDraft={{ id: 1, text: "Run pytest cleanly" }}
        onFetchWorkspaceFiles={async () => []}
        onChangeReasoningLevel={vi.fn()}
        onTogglePreserveThinking={vi.fn()}
        onToggleWeb={vi.fn()}
        onChangeTerminalMode={vi.fn()}
        onSendMessage={vi.fn()}
        onSlashAction={vi.fn()}
        onStopStream={vi.fn()}
        onOpenPalette={vi.fn()}
      />,
    );
    const box = screen.getByPlaceholderText(/Message local model/i) as HTMLTextAreaElement;
    expect(box.value).toBe("Run pytest cleanly");
  });
});

describe("Sidebar per-workspace chat isolation and chat deletion", () => {
  it("groups chats strictly under their own workspace and deletes chats and workspaces cleanly", async () => {
    const onSelectWorkspace = vi.fn();
    const onDeleteSession = vi.fn().mockResolvedValue(undefined);
    const onDeleteWorkspace = vi.fn().mockResolvedValue(undefined);
    const sessions = [
      {
        id: "s_alpha",
        workspace_root: "/tmp/proj-alpha",
        title: "Alpha API Fix",
        provider: "lmstudio" as const,
        active_model_id: "google/gemma-4-26b-a4b-qat",
        web_enabled: false,
        chat_only: false,
        terminal_mode: "advanced" as const,
        reasoning_mode: "fast" as const,
        reasoning_level: "off",
        preserve_thinking: false,
        rollover_mode: "auto" as const,
        active_handoff_note: "",
        last_prompt_tokens: 0,
        last_prefix_hash: "",
        last_prefix_len: 0,
        created_at: "2026-12-10T00:00:00Z",
        updated_at: "2026-12-10T00:00:00Z",
      },
      {
        id: "s_beta",
        workspace_root: "/tmp/proj-beta",
        title: "Beta Migration",
        provider: "lmstudio" as const,
        active_model_id: "unsloth/inkling-2-mini",
        web_enabled: false,
        chat_only: false,
        terminal_mode: "advanced" as const,
        reasoning_mode: "think" as const,
        reasoning_level: "high",
        preserve_thinking: false,
        rollover_mode: "auto" as const,
        active_handoff_note: "",
        last_prompt_tokens: 0,
        last_prefix_hash: "",
        last_prefix_len: 0,
        created_at: "2026-12-10T00:01:00Z",
        updated_at: "2026-12-10T00:01:00Z",
      },
    ];

    render(
      <Sidebar
        workspaces={["/tmp/proj-alpha", "/tmp/proj-beta", "/tmp/proj-empty"]}
        workspaceRoot="/tmp/proj-alpha"
        onSelectWorkspace={onSelectWorkspace}
        onDeleteWorkspace={onDeleteWorkspace}
        sessions={sessions}
        activeSessionId="s_alpha"
        onSelectSession={vi.fn()}
        onNewSession={vi.fn()}
        onDeleteSession={onDeleteSession}
        onOpenWorkspaceSettings={vi.fn()}
        onOpenSkills={vi.fn()}
        onOpenSettings={vi.fn()}
        theme="dark"
        onToggleTheme={vi.fn()}
      />,
    );

    expect(screen.getByRole("region", { name: "Workspace proj-alpha" })).toHaveTextContent("Alpha API Fix");
    expect(screen.getByRole("region", { name: "Workspace proj-alpha" })).not.toHaveTextContent("Beta Migration");
    expect(screen.getByRole("region", { name: "Workspace proj-beta" })).toHaveTextContent("Beta Migration");
    expect(screen.getByRole("region", { name: "Workspace proj-empty" })).toHaveTextContent("No chats yet");

    fireEvent.click(screen.getByRole("button", { name: "Select workspace proj-beta" }));
    expect(onSelectWorkspace).toHaveBeenCalledWith("/tmp/proj-beta");

    fireEvent.click(screen.getByRole("button", { name: "Delete chat Beta Migration" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete chat Beta Migration" }));
    expect(onDeleteSession).toHaveBeenCalledWith("s_beta");

    fireEvent.click(screen.getByRole("button", { name: "Delete workspace proj-empty" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete workspace proj-empty" }));
    expect(onDeleteWorkspace).toHaveBeenCalledWith("/tmp/proj-empty");
  });

  it("handles Tab/Escape cleanly in Composer menus and surfaces iGPU warnings in Settings", () => {
    const onStopStream = vi.fn();
    render(
      <Composer
        phase="STREAMING"
        activeModelId="Inkling-2-Mini-GGUF"
        activeModelInfo={null}
        reasoningMode="fast"
        reasoningLevel="low"
        preserveThinking={false}
        webEnabled={false}
        terminalMode="advanced"
        skills={[]}
        onFetchWorkspaceFiles={async () => []}
        onChangeReasoningLevel={vi.fn()}
        onTogglePreserveThinking={vi.fn()}
        onToggleWeb={vi.fn()}
        onChangeTerminalMode={vi.fn()}
        onSendMessage={vi.fn()}
        onSlashAction={vi.fn()}
        onStopStream={onStopStream}
        onOpenPalette={vi.fn()}
      />,
    );

    const ta = screen.getByPlaceholderText(/Message local model/i) as HTMLTextAreaElement;
    fireEvent.change(ta, { target: { value: "/ch" } });
    expect(screen.getByRole("listbox", { name: "Slash commands" })).toBeInTheDocument();

    fireEvent.keyDown(ta, { key: "Tab" });
    expect(ta.value).toBe("/chat ");

    fireEvent.change(ta, { target: { value: "/ch" } });
    fireEvent.keyDown(ta, { key: "Escape" });
    expect(screen.queryByRole("listbox", { name: "Slash commands" })).not.toBeInTheDocument();
    expect(onStopStream).not.toHaveBeenCalled();

    render(
      <SettingsModal
        open={true}
        settings={null}
        workspaceRoot="/tmp/proj-alpha"
        provider="unsloth"
        onChangeProvider={vi.fn()}
        models={[
          {
            model_id: "Inkling-2-Mini-GGUF",
            provider: "unsloth",
            is_loaded: true,
            dialect: "inkling_loop",
            context_length: 150528,
            igpu_warning: "Loaded context_length=150,528 exceeds iGPU safe limit (32,768); prefer 16,384–24,576.",
            capability_source: "profile",
            reasoning_ui_mode: "slider",
            reasoning_levels: ["off", "low", "medium", "high", "xhigh", "max"],
            default_reasoning_level: "low",
            supports_preserve_thinking: true,
          },
        ]}
        modelsError={null}
        activeModelId="Inkling-2-Mini-GGUF"
        onSelectModel={vi.fn()}
        onRefreshModels={vi.fn()}
        rules={[]}
        preflight={null}
        onRunPreflight={vi.fn()}
        onSaveSettings={vi.fn().mockResolvedValue(undefined)}
        onRevokeRule={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText(/Loaded context_length=150,528 exceeds iGPU safe limit/i)).toBeInTheDocument();
  });
});
