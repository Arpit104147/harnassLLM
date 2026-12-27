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
        onFindSkill={vi.fn().mockResolvedValue([])}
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

  it("shows the real limit in a new session, says who sets it, and leads to both settings", () => {
    const h = {
      mode: "code",
      activeSession: null,
      settings: { rollover_mode: "auto", soft_token_cap: 100_000 },
      telemetry: null,
      modelContext: 16_384,
      longFrom: 12_288,
      live: null,
      notes: null,
      projectPrompts: null,
      refreshInspector: vi.fn(),
    } as unknown as Harness;
    const onChatLimit = vi.fn();
    const onModelContext = vi.fn();
    const panel = (over: Partial<Harness> = {}, ownEngine = true) => (
      <DetailsPanel
        h={{ ...h, ...over } as Harness}
        tab="context"
        onSelectTab={vi.fn()}
        onClose={vi.fn()}
        onChatLimit={onChatLimit}
        onModelContext={ownEngine ? onModelContext : undefined}
      />
    );
    const { rerender } = render(panel());
    expect(screen.getByText("0 of 12,288 tokens")).toBeInTheDocument();
    expect(screen.getByText(/a quarter of the 16,384 tokens it can hold stays free/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Change your limit for a chat" }));
    expect(onChatLimit).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "Change what the model can hold" }));
    expect(onModelContext).toHaveBeenCalledOnce();

    // The own limit is the smaller one, and another program runs the model
    rerender(panel({ longFrom: 10_000, settings: { soft_token_cap: 10_000 } as Harness["settings"] }, false));
    expect(screen.getByText("0 of 10,000 tokens")).toBeInTheDocument();
    expect(screen.queryByText(/a quarter of the/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Change what the model can hold" })).toBeNull();
  });

  it("says what a chat with a service costs, and leaves out what is only known on this computer", () => {
    const spent = (INR: number, unpriced = false) =>
      ({ costs: { INR }, read_tokens: 57_033, cached_tokens: 47_616, written_tokens: 6_801, unpriced });
    const h = {
      mode: "chat", activeSession: { id: "s1", rollover_mode: "auto" }, settings: { soft_token_cap: 30_000 }, telemetry: null, live: null,
      model: { service: "Sarvam", price: { currency: "INR", read: 14, write: 55 } }, modelContext: 1_048_576, longFrom: 30_000,
      spending: { chat: spent(0.518), today: spent(1.65), month: spent(12.4, true) },
      refreshInspector: vi.fn(),
    } as unknown as Harness;
    render(<DetailsPanel h={h} tab="context" onSelectTab={vi.fn()} onClose={vi.fn()} />);
    const costs = screen.getByRole("region", { name: "What it costs" });
    expect(costs).toHaveTextContent("This chat₹0.52Today₹1.65This month₹12.40 and more");
    expect(costs).toHaveTextContent("Read in this chat57,033 tokensRead again, for less47,616 of themWritten in this chat6,801 tokens");
    expect(costs).toHaveTextContent("from the prices of Sarvam, without tax");
    expect(screen.getByText("Writing")).toBeInTheDocument();
    expect(screen.queryByText("Reading")).toBeNull();
    expect(screen.queryByText("Earlier messages")).toBeNull();
  });

  it("shows the notes with the last step first, in the time of the reader", () => {
    const step = (n: number) => `### Step ${n} | 2026-12-27T16:25:23+00:00 | Model: \`m\`\n- **Action:** \`run\` -> \`do ${n}\`\n`;
    const worklog = `# Steps of this session\n\n${Array.from({ length: 25 }, (_, n) => step(n + 1)).join("\n")}`;
    const handoff = "- **Last step:** `Step 25` at `2026-12-27T16:25:23+00:00`";
    const h = { mode: "code", activeSession: { id: "s1" }, worklog: { handoff, worklog }, refreshInspector: vi.fn() } as unknown as Harness;
    render(<DetailsPanel h={h} tab="notes" onSelectTab={vi.fn()} onClose={vi.fn()} />);
    const time = new Date("2026-12-27T16:25:23Z").toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    expect(document.body.textContent).not.toContain("T16:25:23");
    expect(screen.getAllByRole("heading", { name: /^Step \d/ }).map((x) => x.textContent)[0]).toBe(`Step 25 | ${time} | Model: m`);
    expect(screen.getAllByRole("heading", { name: /^Step \d/ })).toHaveLength(20);
    fireEvent.click(screen.getByRole("button", { name: "Show all 25 steps" }));
    expect(screen.getAllByRole("heading", { name: /^Step \d/ })).toHaveLength(25);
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
      modelContext: 16_384,
      longFrom: 10_000,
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
      max_skills: 5,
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
