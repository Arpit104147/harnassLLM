import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Conversation, type ConversationActions } from "../features/conversation/Conversation";
import { WorkBlock } from "../features/conversation/WorkBlock";
import { DetailsPanel } from "../features/details/DetailsPanel";
import { GeneralPage } from "../features/settings/GeneralPage";
import { applyTurnEvent, newTurn } from "../state/liveTurn";
import { buildTimeline } from "../state/timeline";
import type { Harness } from "../state/useHarness";
import type { StoredMessage } from "../api/client";

const noopActions: ConversationActions = {
  undoEdit: vi.fn(),
  resend: vi.fn(),
  resolvePermission: vi.fn(),
  loadAttachment: vi.fn(async () => new Blob()),
};

describe("v0.6.4 Code-mode UI upgrades", () => {
  it("shows +N -M delta chips, multi-edit badge, Open button, and Explore card in WorkBlock", () => {
    const onUndo = vi.fn();
    const onOpenFile = vi.fn();
    render(
      <WorkBlock
        onUndo={onUndo}
        onOpenFile={onOpenFile}
        parts={[
          {
            kind: "tools",
            items: [
              {
                call: { id: "e1", name: "edit", arguments: { path: "src/app.py" } },
                result: {
                  tool_call_id: "e1",
                  tool_name: "edit",
                  ok: true,
                  output: "Edited `src/app.py` (3 edits, +12 -4, snapshot=step_9).",
                  diff: "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n",
                },
              },
              {
                call: { id: "x1", name: "explore", arguments: { question: "Where is auth?" } },
                result: {
                  tool_call_id: "x1",
                  tool_name: "explore",
                  ok: true,
                  output: "[Explore: 2 reads, 1 search]\n`auth.py:10` defines `verify_token`.",
                },
              },
            ],
          },
        ]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Edited 1 file \(3 edits\), explored the codebase/i }));
    expect(screen.getAllByText("+12")).toHaveLength(2); // the sum in the line, and the step itself
    expect(screen.getAllByText("−4")).toHaveLength(2);
    expect(screen.getByText("3 edits")).toBeInTheDocument();
    expect(screen.getByText("2 reads, 1 search")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    expect(onOpenFile).toHaveBeenCalledWith("src/app.py");

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndo).toHaveBeenCalledWith(9);

    fireEvent.click(screen.getByRole("button", { name: /Explore Where is auth\?/i }));
    expect(screen.getByText("auth.py:10")).toBeInTheDocument();
  });

  it("renders verify_edit and test_check as semantic banners instead of user bubbles", () => {
    const msgs = [
      { id: 1, turn_index: 1, is_archived: false, message: { role: "user", content: "Fix bug", created_at: "" } },
      { id: 2, turn_index: 1, is_archived: false, message: { role: "user", name: "verify_edit", content: "[Verify changes] ...", created_at: "" } },
      { id: 3, turn_index: 1, is_archived: false, message: { role: "user", name: "test_check", content: "All tests pass.", created_at: "" } },
    ] as unknown as StoredMessage[];
    const timeline = buildTimeline(msgs);
    expect(timeline.filter((e) => e.kind === "user")).toHaveLength(1);
    render(<Conversation timeline={timeline} live={null} project="/w" canRewrite={false} actions={noopActions} empty={null} />);
    expect(screen.getByText("Checking edited code with a command")).toBeInTheDocument();
    expect(screen.getByText("All tests pass.")).toBeInTheDocument();
    expect(screen.queryByText("[Verify changes] ...")).not.toBeInTheDocument();
  });

  it("unfolds what the app told the model", () => {
    const note = "Compared with your task: 1 of 3 rules are done, 2 missing\n\n- The bag holds 100 litres";
    const msgs = [
      { id: 1, turn_index: 1, is_archived: false, message: { role: "user", name: "test_check", content: note, created_at: "" } },
    ] as unknown as StoredMessage[];
    render(<Conversation timeline={buildTimeline(msgs)} live={null} project="/w" canRewrite={false} actions={noopActions} empty={null} />);
    const line = screen.getByText("Compared with your task: 1 of 3 rules are done, 2 missing");
    const fold = line.closest("details") as HTMLDetailsElement;
    expect(fold.open).toBe(false);
    fireEvent.click(line.closest("summary") as HTMLElement);
    expect(fold).toHaveTextContent("- The bag holds 100 litres");
  });

  it("updates live explore counters and verify_nudge divider from SSE events", () => {
    let turn = newTurn(new AbortController(), [], 0);
    turn = applyTurnEvent(
      turn,
      {
        type: "explore_step",
        data: { tool_call_id: "x1", question: "q", step: 1, reads: 2, searches: 1, maps: 0, current_action: "Reading a.py", done: false },
      },
      10,
    );
    expect(turn.explore?.reads).toBe(2);
    turn = applyTurnEvent(turn, { type: "verify_nudge", data: { files: ["src/a.py"] } }, 20);
    expect(turn.timeline[turn.timeline.length - 1]).toMatchObject({
      kind: "divider",
      tone: "verify",
      text: "Checking src/a.py with a command",
    });
  });

  it("groups ChangesTab by file with summary stats and toggles to Timeline", () => {
    const onOpenFile = vi.fn();
    const undoEdit = vi.fn(async () => {});
    const h = {
      mode: "code",
      activeSession: { id: "s1", workspace_root: "/w" },
      snapshots: [
        { step_id: 1, target_path: "/w/src/a.py", created_new: false },
        { step_id: 2, target_path: "/w/src/a.py", created_new: false },
        { step_id: 3, target_path: "/w/src/b.py", created_new: true },
      ],
      timeline: [
        {
          kind: "assistant",
          id: "a1",
          parts: [
            {
              kind: "tools",
              items: [
                {
                  call: { id: "c1", name: "edit", arguments: { path: "src/a.py" } },
                  result: { tool_call_id: "c1", tool_name: "edit", ok: true, output: "Edited `src/a.py` (+3 -1, snapshot=step_1)." },
                },
                {
                  call: { id: "c2", name: "edit", arguments: { path: "src/a.py" } },
                  result: { tool_call_id: "c2", tool_name: "edit", ok: true, output: "Edited `src/a.py` (+5 -2, snapshot=step_2)." },
                },
              ],
            },
          ],
          notices: [],
        },
      ],
      live: null,
      refreshInspector: vi.fn(async () => {}),
      undoEdit,
    } as unknown as Harness;

    render(<DetailsPanel h={h} tab="changes" onSelectTab={vi.fn()} onClose={vi.fn()} onOpenFile={onOpenFile} />);
    expect(screen.getByText("2 files changed")).toBeInTheDocument();
    expect(screen.getAllByText("+8").length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText("−3").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("2×")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Open src/a.py" }));
    expect(onOpenFile).toHaveBeenCalledWith("src/a.py");

    fireEvent.click(screen.getByRole("button", { name: "Timeline" }));
    expect(screen.getAllByText("src/a.py")).toHaveLength(2);
  });

  it("exposes verify_after_edit and explore_tool toggles in GeneralPage", async () => {
    const set = vi.fn();
    const draft = {
      max_output_tokens: 3072,
      max_steps_per_turn: 60,
      max_skills: 5,
      second_look: true,
      test_after_answer: false,
      verify_after_edit: true,
      explore_tool: true,
      code_craft_review: false,
      check_app_updates: true,
    } as never;
    const updates = {
      update: { latest: "", url: "", problem: "", installed: "" },
      here: "0.6.4",
      checking: false,
      busy: false,
      problem: "",
      read: vi.fn(async () => {}),
      check: vi.fn(async () => {}),
      install: vi.fn(async () => {}),
      restart: vi.fn(async () => {}),
    } as never;

    render(<GeneralPage draft={draft} set={set} updates={updates} />);
    expect(screen.getByText("Code verification & accuracy")).toBeInTheDocument();
    const verify = screen.getByRole("switch", { name: "Prompt to verify code edits with a command" });
    const explore = screen.getByRole("switch", { name: "Allow read-only Explore sub-agent" });
    expect(verify).toBeChecked();
    expect(explore).toBeChecked();
    fireEvent.click(verify);
    fireEvent.click(explore);
    await waitFor(() => {
      expect(set).toHaveBeenCalledWith({ verify_after_edit: false });
      expect(set).toHaveBeenCalledWith({ explore_tool: false });
    });
  });
});
