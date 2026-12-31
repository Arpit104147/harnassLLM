import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Composer, justText, SLASH_COMMANDS } from "../features/composer/Composer";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { editable } from "../features/settings/draft";
import { LengthPage } from "../features/settings/LengthPage";
import { useHarness, type Harness } from "../state/useHarness";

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
        unsent={{ current: justText("") }}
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
    // One menu with all five choices; an old setting reads as Archive
    expect(screen.queryByText("Automatic shortening style")).toBeNull();
    const menu = screen.getByRole("combobox", { name: "When a chat gets long" });
    expect(menu).toHaveTextContent("Automatically archive older messages");
    fireEvent.click(menu);
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Automatically archive older messages",
      "Automatically fast compress",
      "Automatically smart compress",
      "Remind me first",
      "Do nothing",
    ]);
    fireEvent.click(screen.getByRole("option", { name: "Automatically smart compress" }));
    expect(set).toHaveBeenCalledWith({ rollover_mode: "auto", auto_rollover_strategy: "smart_compress" });
  });
});

it("explains the effective online limit, each shortening action and the fresh start", () => {
  const model = { service: "Sarvam", model_id: "cloud/sarvam/105b", context_length: 128_000 };
  const h = {
    mode: "code", activeSession: { id: "s1" }, settings: { soft_token_cap: 10_000, online_token_cap: 1_000_000 },
    model, models: [model], activeModelId: model.model_id, modelContext: 128_000, longFrom: 96_000,
    live: null, refreshInspector: vi.fn(), archive: vi.fn(),
  } as unknown as Harness;
  render(<DetailsPanel h={h} tab="context" onSelectTab={vi.fn()} onClose={vi.fn()} />);
  expect(screen.getByText("Your limit for a chat").parentElement).toHaveTextContent("96,000, because the model holds 128,000");
  for (const [name, description] of [
    ["Archive older", "Save older messages to disk without a summary."],
    ["Fast compress", "The app summarizes older messages without calling the model."],
    ["Smart compress", "The model summarizes older messages and keeps the latest exchange."],
    ["Start the next task fresh", "Archive the entire chat and start without a summary."],
  ]) {
    expect(screen.getByRole("button", { name })).toHaveAccessibleDescription(description);
    expect(screen.getByText(description)).toBeVisible();
  }
  expect(screen.getByText(/\/compress all/)).toBeVisible();
  const draft = editable({ ...h.settings, rollover_floor_tokens: 2800, rollover_mode: "auto" } as never);
  render(<LengthPage draft={draft} saved={draft} h={h} set={vi.fn()} onEnginePage={vi.fn()} />);
  expect(screen.getByRole("alert")).toHaveTextContent(/1,000,000.*128,000.*96,000/);
});

it("sends the current model capacity, explains an overshoot and waits for checkpoint confirmation", async () => {
  const model = { model_id: "cloud/sarvam/105b", service: "Sarvam", context_length: 128_000 };
  const session = {
    id: "s1", provider: "openai_compat", workspace_root: ".", active_model_id: model.model_id,
    online_context_length: 128_000,
  };
  const calls: [string, Record<string, unknown>][] = [];
  const reason = "Above the 6,000-token goal because the last 2 messages use 7,200 tokens.";
  const replies: Record<string, unknown> = {
    "/sessions": [session], "/models": [model], "/workspaces": { workspace_root: ".", workspaces: [] },
    "/settings": { soft_token_cap: 10_000, online_token_cap: 1_000_000 },
    "/sessions/s1/transcript": { messages: [] },
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const path = new URL(url).pathname;
    if (init.method === "POST") {
      calls.push([path, JSON.parse(String(init.body))]);
      return Response.json({ triggered: true, before_tokens: 98_000, after_tokens: 7_800, kept_reason: reason });
    }
    return Response.json(path.endsWith("/job") ? null : replies[path] ?? []);
  });
  window.sessionStorage.setItem("harnass_open", session.id);
  const { result, unmount } = renderHook(useHarness);
  try {
    await waitFor(() => expect(result.current.longFrom).toBe(96_000));
    await act(() => result.current.archive("archive"));
    expect(result.current.timeline.at(-1)).toMatchObject({ kind: "divider", text: expect.stringContaining(reason) });
    await act(() => result.current.archive("fast-compress"));
    await act(() => result.current.archive("compress"));
    await act(() => result.current.archive("checkpoint"));
    expect(result.current.checkpointPending).toBe(true);
    act(() => result.current.finishCheckpoint(false));
    expect(calls).toHaveLength(3);
    await act(() => result.current.archive("checkpoint", "Done"));
    act(() => result.current.finishCheckpoint(true));
    await waitFor(() => expect(calls).toHaveLength(4));
    expect(calls.map(([path, body]) => [path, body.context_length])).toEqual([
      ["/sessions/s1/archive", 128_000], ["/sessions/s1/compress", 128_000],
      ["/sessions/s1/compress", 128_000], ["/sessions/s1/checkpoint", 128_000],
    ]);
    expect(calls[3][1].note).toBe("Done");

    replies["/models"] = [{ ...model, model_id: "cloud/groq/105b", service: "Groq", context_length: 32_000 }];
    await act(() => result.current.refreshModels());
    expect(result.current.activeModelId).toBe(session.active_model_id);
    expect(result.current.model).toBeNull();
    expect(result.current.longFrom).toBe(96_000);
    replies["/models"] = [{ ...model, context_length: 64_000 }];
    await act(() => result.current.refreshModels());
    expect(result.current.longFrom).toBe(48_000);
  } finally {
    unmount();
    vi.unstubAllGlobals();
    window.sessionStorage.removeItem("harnass_open");
  }
});

it("opens the original request and tool output from the Archive tab after compression", async () => {
  const readArchiveSlice = vi.fn().mockResolvedValue({
    content: "## Turn 1\n\n### User\nBuild this exactly.\nKeep port 8443.\n\n### Tool (`read`)\nresult1x0",
    end_line: 8, total_lines: 8,
  });
  const h = {
    mode: "code", activeSession: { id: "s1" }, live: null, refreshInspector: vi.fn(),
    client: { readArchiveSlice },
    archives: {
      compressed_summary: "Work in progress.", compressed_summary_mode: "fast",
      chunks: [{ turn_start: 1, turn_end: 1, summary: "Build this exactly.", chunk_name: "chunk_001.md" }],
    },
  } as unknown as Harness;
  render(<DetailsPanel h={h} tab="archive" onSelectTab={vi.fn()} onClose={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: /Build this exactly/ }));
  expect(readArchiveSlice).toHaveBeenCalledWith("s1", "chunk_001.md");
  expect(await screen.findByText(/Build this exactly. Keep port 8443./)).toBeVisible();
  expect(screen.getByText(/result1x0/)).toBeVisible();
});
