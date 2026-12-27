import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Composer } from "../features/composer/Composer";
import { Conversation } from "../features/conversation/Conversation";
import { DiffView } from "../features/conversation/DiffView";
import { TurnStatus } from "../features/conversation/TurnStatus";
import { splitMarkdown } from "../features/conversation/splitMarkdown";
import { worthShowing } from "../features/pictures/worthShowing";
import { EngineCard } from "../features/sidebar/EngineCard";
import type { LiveTurn } from "../state/liveTurn";
import type { Harness } from "../state/useHarness";
import { setLiveTokenSpeed } from "../utils/appearance";

describe("worthShowing", () => {
  it("hides short, trivial, command-only, yes/no and already-visual answers", () => {
    expect(worthShowing("OK")).toBe(false);
    expect(worthShowing("Yes, it works.")).toBe(false);
    expect(worthShowing("Run:\n```bash\nfree -h\n```")).toBe(false);
    const visual = "Here is a step-by-step chart.\n```chart\n{}\n```\n" + "Explanation text. ".repeat(15);
    expect(worthShowing(visual)).toBe(false);
    const yesNo = "Yes, Python supports generators natively. " + "More detail here. ".repeat(8);
    expect(worthShowing(yesNo, "Does Python support generators?")).toBe(false);
  });

  it("shows for substantial explanatory answers", () => {
    const rich =
      "A binary search tree stores keys so left descendants are smaller and right descendants are larger. " +
      "Searching takes O(log n) time on balanced trees and O(n) in the worst case when skewed. " +
      "Balancing algorithms like AVL and red-black trees rotate nodes after insertions.";
    expect(worthShowing(rich, "Explain binary search trees")).toBe(true);
  });
});

describe("splitMarkdown cross-paragraph references", () => {
  it("attaches reference link and footnote definitions outside code fences", () => {
    const doc = [
      "Read the [docs][h] and see note[^1].",
      "",
      "```md",
      "[h]: https://ignored.example",
      "```",
      "",
      "Second paragraph.",
      "",
      "[h]: https://real.example",
      "[^1]: Footnote body.",
    ].join("\n");
    const blocks = splitMarkdown(doc);
    expect(blocks[0]).toContain("[h]: https://real.example");
    expect(blocks[0]).toContain("[^1]: Footnote body.");
    expect(blocks[0]).not.toContain("ignored.example");
  });
});

describe("Composer keyboard navigation and Escape guard", () => {
  it("moves active option with ArrowDown and stops Tab completion after Escape", () => {
    const onSlash = vi.fn();
    render(
      <Composer
        mode="chat"
        busy={false}
        placeholder="Message"
        modelMenu={null}
        webEnabled={false}
        shellEnabled={false}
        terminalMode="advanced"
        canSeeImages={null}
        jobProblem={null}
        draft={null}
        unsent={{ current: { text: "", draftId: 0 } }}
        skills={[]}
        onFindSkill={vi.fn(async () => null)}
        onFindFiles={vi.fn(async () => [])}
        onToggleWeb={vi.fn()}
        onToggleShell={vi.fn()}
        onChangeTerminalMode={vi.fn()}
        onSend={vi.fn()}
        onStop={vi.fn()}
        onSlash={onSlash}
      />,
    );
    const box = screen.getByLabelText("Message");
    fireEvent.change(box, { target: { value: "/" } });
    const opts = screen.getAllByRole("option");
    expect(opts[0]).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(opts[1]).toHaveAttribute("aria-selected", "true");

    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryAllByRole("option")).toHaveLength(0);
    fireEvent.keyDown(box, { key: "Tab" });
    expect(onSlash).not.toHaveBeenCalled();
  });
});

describe("Conversation v0.4.5 UX", () => {
  it("collapses long pastes, dismisses skill pill, and renders branch link", () => {
    const resend = vi.fn();
    const fork = vi.fn();
    const openParent = vi.fn();
    const longText = Array.from({ length: 15 }, (_, i) => `Line ${i + 1}`).join("\n");
    render(
      <Conversation
        timeline={[
          { kind: "user", id: "u1", messageId: 1, text: longText, attachments: [] },
          {
            kind: "assistant",
            id: "a1",
            messageId: 2,
            skill: "linux-help",
            parts: [{ kind: "text", text: "Answer text" }],
            notices: [],
          },
        ]}
        parentSession={{ id: "parent-1", title: "Original chat" }}
        live={null}
        project="."
        canRewrite
        skills={[
          {
            name: "linux-help",
            title: "Linux help",
            description: "Help",
            mode: "chat",
            source: "builtin",
            enabled: true,
          } as never,
        ]}
        actions={{
          undoEdit: vi.fn(),
          resend,
          fork,
          openParent,
          resolvePermission: vi.fn(),
          loadAttachment: vi.fn(async () => new Blob()),
        }}
        empty={null}
      />,
    );
    expect(screen.getByRole("button", { name: "Show all 15 lines" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show all 15 lines" }));
    expect(screen.getByRole("button", { name: "Collapse" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Original chat" }));
    expect(openParent).toHaveBeenCalledWith("parent-1");

    fireEvent.click(screen.getByRole("button", { name: "Try again without this skill" }));
    expect(resend).toHaveBeenCalledWith(expect.objectContaining({ messageId: 1 }), longText, "none");

    fireEvent.click(screen.getAllByRole("button", { name: "Branch from here" })[0]);
    expect(fork).toHaveBeenCalledWith(1);
  });
});

describe("TurnStatus and EngineCard telemetry", () => {
  it("shows KV badge while reading, omits live tok/s by default, and shows it when enabled", () => {
    window.localStorage.clear();
    setLiveTokenSpeed(false);
    const now = performance.now();
    const reading: LiveTurn = {
      controller: new AbortController(),
      timeline: [],
      answer: { kind: "assistant", id: "a", parts: [], notices: [] },
      stage: "reading",
      startedAt: now - 1000,
      stageStartedAt: now - 500,
      step: 1,
      permissionPrompt: null,
      kvStatus: "Warm",
    };
    const { rerender } = render(<TurnStatus turn={reading} />);
    expect(screen.getByText("KV Warm")).toBeInTheDocument();

    const writing: LiveTurn = {
      ...reading,
      stage: "writing",
      firstTokenAt: now - 2000,
      writtenChars: 80,
    };
    rerender(<TurnStatus turn={writing} />);
    expect(screen.queryByText(/tok\/s/)).toBeNull();

    act(() => setLiveTokenSpeed(true));
    rerender(<TurnStatus turn={writing} />);
    expect(screen.getByText(/tok\/s/)).toBeInTheDocument();
    act(() => setLiveTokenSpeed(false));
  });

  it("shows the kind of the engine, and how the memory is shared", () => {
    const h = {
      provider: "llamacpp",
      models: [],
      modelsChecked: true,
      modelsError: null,
      activeModelId: "m1",
      model: null,
      loadingModelId: null,
      client: null,
      setBanner: vi.fn(),
      loadModel: vi.fn(),
      useOwnEngine: vi.fn(),
    } as unknown as Harness;
    const overview = {
      status: {
        state: "ready",
        model_id: "m1",
        model_name: "Demo",
        context_length: 16384,
        engine_kind: "Vulkan",
        ignored: [],
      },
      // 1.5 GB of the model only mirror its file, which `memory_used` leaves out
      system: { memory_used: 8.1e9, memory_total: 10e9, cpu_percent: 25, engine_memory: 4e9, engine_mapped: 1.5e9 },
    } as never;
    const { container } = render(
      <EngineCard
        h={h}
        overview={overview}
        showBuiltIn
        canStepIn={false}
        onSetUp={vi.fn()}
        onEngineChanged={vi.fn()}
      />,
    );
    expect(screen.getByText(/Vulkan/)).toBeInTheDocument();
    const memory = container.querySelector(".memory")!;
    expect(memory).toHaveClass("critical");
    expect(memory.querySelector(".memory-words")).toHaveTextContent("Model 4.0Other 5.6Free 0.4 GB");
    expect([...memory.querySelectorAll(".memory-bar > span")].map((s) => (s as HTMLElement).style.width)).toEqual(["40%", "56%"]);
    expect(screen.getByText("CPU 25%")).toBeInTheDocument();
  });
});

describe("DiffView split mode", () => {
  it("switches between Unified and Split views", () => {
    const diff = ["@@ -1,2 +1,2 @@", "-const a = 1;", "+const a = 2;", " const b = 3;"].join("\n");
    const { container } = render(<DiffView diff={diff} />);
    expect(container.querySelector(".diff-split")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Split" }));
    expect(container.querySelector(".diff-split")).not.toBeNull();
    expect(container.querySelectorAll(".diff-split-row").length).toBeGreaterThan(0);
  });
});
