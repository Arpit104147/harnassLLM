import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChatTitle } from "../features/conversation/ChatTitle";
import { CommandRunnerContext, Markdown } from "../features/conversation/Markdown";
import { Welcome } from "../features/conversation/Welcome";
import { ContextPopover } from "../features/details/ContextPopover";
import { GeneralPage } from "../features/settings/GeneralPage";
import { Sidebar } from "../features/sidebar/Sidebar";
import {
  applyAppearance,
  getReadingWidth,
  getVisualEffects,
  setReadingWidth,
  setVisualEffects,
} from "../utils/appearance";

describe("v0.4.6 appearance controls", () => {
  beforeEach(() => {
    window.localStorage.clear();
    document.documentElement.removeAttribute("data-visuals");
    document.documentElement.removeAttribute("data-width");
    document.documentElement.removeAttribute("data-contrast");
  });

  it("defaults visual effects on and reading width standard, then persists toggles", () => {
    applyAppearance();
    expect(getVisualEffects()).toBe(true);
    expect(getReadingWidth()).toBe("standard");
    expect(document.documentElement.getAttribute("data-visuals")).toBe("rich");
    expect(document.documentElement.getAttribute("data-width")).toBe("standard");

    setVisualEffects(false);
    setReadingWidth("wide");
    expect(document.documentElement.getAttribute("data-visuals")).toBe("calm");
    expect(document.documentElement.getAttribute("data-width")).toBe("wide");
    expect(window.localStorage.getItem("harnass_visual_fx")).toBe("off");
    expect(window.localStorage.getItem("harnass_reading_width")).toBe("wide");
  });

  it("syncs Visual effects and Reading width between GeneralPage and Sidebar", () => {
    const draft = {
      max_output_tokens: 2048,
      max_steps_per_turn: 40,
      second_look: true,
      test_after_answer: false,
      check_app_updates: false,
    } as never;
    const updates = {
      update: null,
      read: vi.fn(),
      check: vi.fn(),
      install: vi.fn(),
      later: vi.fn(),
    } as never;
    render(
      <>
        <Sidebar
          mode="chat"
          screen="chat"
          onChangeScreen={vi.fn()}
          modelsNav={null}
          sessions={[]}
          activeSessionId={null}
          liveStatus={{}}
          jobProgress={{}}
          projects={[]}
          project=""
          engineCard={null}
          theme="light"
          onSearch={vi.fn(async () => [])}
          onOpen={vi.fn()}
          onNew={vi.fn()}
          onLabel={vi.fn()}
          onDelete={vi.fn()}
          onOpenProject={vi.fn()}
          onDeleteProject={vi.fn()}
          skillsOpen={false}
          onOpenSkills={vi.fn()}
          onOpenSettings={vi.fn()}
          user={null}
          onOpenProfile={vi.fn()}
          onToggleTheme={vi.fn()}
          onHide={vi.fn()}
        />
        <GeneralPage draft={draft} set={vi.fn()} updates={updates} />
      </>,
    );
    const sidebarBtn = screen.getByRole("button", { name: "Disable visual effects" });
    expect(sidebarBtn).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(sidebarBtn);
    expect(document.documentElement.getAttribute("data-visuals")).toBe("calm");
    expect(screen.getByRole("button", { name: "Enable visual effects" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("switch", { name: "Visual effects" })).toHaveAttribute("aria-checked", "false");

    const widthSelect = screen.getByLabelText("Reading width");
    fireEvent.change(widthSelect, { target: { value: "wide" } });
    expect(document.documentElement.getAttribute("data-width")).toBe("wide");
  });

  it("shows Welcome dashboard cards only when visual effects are enabled", () => {
    setVisualEffects(true);
    const openSession = vi.fn();
    render(
      <Welcome
        mode="chat"
        project=""
        notes={null}
        missing={null}
        firstSetup={null}
        dashboard={{
          modelName: "Gemma 4 26B",
          engineKind: "Vulkan",
          ramText: "RAM 12.0 of 33 GB",
          cpuPercent: 14,
          recentSessions: [{ id: "s1", title: "Linux tips" } as never],
          onOpenSession: openSession,
          onOpenModels: vi.fn(),
        }}
        onIdea={vi.fn()}
        onOpenProject={vi.fn()}
        onSetUp={vi.fn()}
        onShowNotes={vi.fn()}
      />,
    );
    expect(screen.getByLabelText("Workspace overview")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Linux tips" }));
    expect(openSession).toHaveBeenCalledWith(expect.objectContaining({ id: "s1" }));

    act(() => {
      setVisualEffects(false);
    });
    expect(screen.queryByLabelText("Workspace overview")).toBeNull();
  });
});

describe("v0.4.6 ChatTitle click-to-rename", () => {
  it("commits trimmed rename on Enter and cancels on Escape", () => {
    const onRename = vi.fn();
    render(<ChatTitle title="Old title" editable onRename={onRename} />);
    fireEvent.click(screen.getByRole("button", { name: "Rename chat: Old title" }));
    const input = screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.change(input, { target: { value: "New title" } });
    fireEvent.keyDown(input, { key: "Escape" });
    expect(onRename).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Rename chat: Old title" }));
    const input2 = screen.getByRole("textbox", { name: "Chat title" });
    fireEvent.change(input2, { target: { value: "  Updated title  " } });
    fireEvent.keyDown(input2, { key: "Enter" });
    expect(onRename).toHaveBeenCalledWith("Updated title");
  });

  it("renders short titles inside .topbar-title-text", () => {
    render(<ChatTitle title="Gemma" editable onRename={vi.fn()} />);
    const text = document.querySelector(".topbar-title-text");
    expect(text).not.toBeNull();
    expect(text?.textContent).toBe("Gemma");
  });
});

describe("v0.4.6 collapsible and copyable inline command output", () => {
  it("auto-collapses long output, expands on click, and copies full output", async () => {
    const longOutput = Array.from({ length: 20 }, (_, i) => `Line ${i + 1}`).join("\n");
    const run = vi.fn(async () => ({
      needs_confirmation: false,
      risk: "safe" as const,
      reason: "",
      ok: true,
      output: longOutput,
      error: "",
    }));
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    render(
      <CommandRunnerContext.Provider value={{ run }}>
        <Markdown text={"```bash\nlscpu\n```"} />
      </CommandRunnerContext.Provider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Run lscpu" }));
    await waitFor(() => expect(screen.getByText("20 lines")).toBeInTheDocument());
    expect(screen.getByText("OK")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show all 20 lines" })).toBeInTheDocument();
    expect(screen.queryByText(/Line 20/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Copy output" }));
    expect(writeText).toHaveBeenCalledWith(longOutput);

    fireEvent.click(screen.getByRole("button", { name: "Show all 20 lines" }));
    expect(screen.getByText(/Line 20/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Collapse" })).toBeInTheDocument();
  });
});

describe("v0.4.6 ContextPopover", () => {
  it("renders slice breakdown, closes on Escape, and opens full details", () => {
    const onClose = vi.fn();
    const onDetails = vi.fn();
    const anchor = { current: document.createElement("button") };
    render(
      <ContextPopover
        anchor={anchor}
        open
        onClose={onClose}
        onDetails={onDetails}
        telemetry={{
          provider: "llamacpp",
          active_model_id: "m",
          dialect: "generic",
          prompt_tokens: 1200,
          completion_tokens: 100,
          hot_tokens_estimate: 1200,
          soft_token_cap: 10000,
          engine_context_length: 16384,
          kv_cache_status: "Warm",
          context_breakdown: {
            system_tokens: 200,
            tools_tokens: 300,
            notes_tokens: 100,
            skills_tokens: 50,
            files_tokens: 150,
            history_tokens: 400,
            free_tokens: 8800,
          },
        }}
      />,
    );
    const dialog = screen.getByRole("dialog", { name: "Context breakdown" });
    expect(dialog).toBeInTheDocument();
    expect(dialog.parentElement).toBe(document.body);
    expect(screen.getByText("System prompt")).toBeInTheDocument();
    expect(screen.getByText("Attached files")).toBeInTheDocument();
    expect(screen.getByText("KV cache: Warm")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "View full details" }));
    expect(onClose).toHaveBeenCalled();
    expect(onDetails).toHaveBeenCalled();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
