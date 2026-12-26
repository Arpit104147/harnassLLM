import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Composer, SLASH_COMMANDS } from "../features/composer/Composer";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { editable } from "../features/settings/draft";
import { LengthPage } from "../features/settings/LengthPage";
import type { Harness } from "../state/useHarness";

describe("v0.6.2 /archive, /fast-compress, and /compress UI", () => {
  it("exposes /archive, /fast-compress, and /compress across chat, research, and code modes", () => {
    for (const cmd of ["/archive", "/fast-compress", "/compress"]) {
      const entry = SLASH_COMMANDS.find((c) => c.cmd === cmd);
      expect(entry).toBeDefined();
      expect(entry?.modes).toEqual(["chat", "research", "code"]);
    }

    const onSlash = vi.fn();
    render(
      <Composer
        mode="chat"
        busy={false}
        placeholder="Ask..."
        modelMenu={null}
        webEnabled={false}
        shellEnabled={false}
        terminalMode="advanced"
        canSeeImages={null}
        jobProblem={null}
        draft={null}
        skills={[]}
        unsent={{ current: { text: "", draftId: 0 } }}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onSlash={onSlash}
        onToggleWeb={vi.fn()}
        onToggleShell={vi.fn()}
        onChangeTerminalMode={vi.fn()}
        onFindFiles={vi.fn().mockResolvedValue([])}
        onFindSkill={vi.fn().mockResolvedValue(null)}
      />,
    );
    const box = screen.getByPlaceholderText("Ask...");

    fireEvent.change(box, { target: { value: "/archive all" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSlash).toHaveBeenLastCalledWith("/archive", "all");

    fireEvent.change(box, { target: { value: "/fast-compress keep API schema" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSlash).toHaveBeenLastCalledWith("/fast-compress", "keep API schema");

    fireEvent.change(box, { target: { value: "/compress keep auth decisions" } });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSlash).toHaveBeenLastCalledWith("/compress", "keep auth decisions");
  });

  it("wires Archive older, Fast compress, Smart compress, and Clear summary in DetailsPanel", () => {
    const archive = vi.fn();
    const clearCompressedSummary = vi.fn();
    const h = {
      mode: "code",
      activeSession: {
        id: "s1",
        rollover_mode: "auto",
      },
      settings: { rollover_mode: "auto", soft_token_cap: 10_000 },
      telemetry: null,
      model: { context_length: 16_384 },
      live: null,
      notes: null,
      projectPrompts: null,
      archives: {
        session_id: "s1",
        chunks: [],
        manifest: "",
        compressed_summary: "Goal:\n- Keep port 8443 active.",
        compressed_summary_mode: "llm",
        compressed_summary_updated_at: "2026-12-26T15:00:00Z",
      },
      scratch: { session_id: "s1", files: [] },
      refreshInspector: vi.fn(),
      updateSession: vi.fn(),
      archive,
      clearCompressedSummary,
    } as unknown as Harness;

    const onSelectTab = vi.fn();
    const { rerender } = render(
      <DetailsPanel h={h} tab="context" onSelectTab={onSelectTab} onClose={vi.fn()} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Archive older" }));
    expect(archive).toHaveBeenLastCalledWith("archive");

    fireEvent.click(screen.getByRole("button", { name: "Fast compress" }));
    expect(archive).toHaveBeenLastCalledWith("fast-compress");

    fireEvent.click(screen.getByRole("button", { name: "Smart compress" }));
    expect(archive).toHaveBeenLastCalledWith("compress");

    rerender(<DetailsPanel h={h} tab="archive" onSelectTab={onSelectTab} onClose={vi.fn()} />);
    expect(screen.getByText(/Smart · LLM/)).toBeInTheDocument();
    expect(screen.getByText(/Keep port 8443 active/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Clear summary" }));
    expect(clearCompressedSummary).toHaveBeenCalledTimes(1);
  });

  it("exposes Automatic shortening style in Settings -> Long chats", () => {
    const baseDraft = editable({
      lmstudio_url: "http://localhost:1234",
      unsloth_url: "http://127.0.0.1:8888",
      custom_url: "http://127.0.0.1:8080",
      soft_token_cap: 10_000,
      rollover_floor_tokens: 2_800,
      max_output_tokens: 3_072,
      max_steps_per_turn: 60,
      rollover_mode: "auto",
      auto_rollover_strategy: "archive",
      terminal_mode: "advanced",
      check_app_updates: true,
    } as never);
    const set = vi.fn();
    const h = { models: [], activeModelId: "", client: null } as unknown as Harness;

    render(
      <LengthPage
        draft={baseDraft}
        saved={baseDraft}
        set={set}
        h={h}
        onEnginePage={vi.fn()}
      />,
    );
    expect(screen.getByText("Automatic shortening style")).toBeInTheDocument();
    expect(screen.getByText("Archive only (0 LLM)")).toBeInTheDocument();
  });
});
