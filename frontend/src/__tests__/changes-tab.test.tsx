import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DetailsPanel } from "../features/details/DetailsPanel";
import type { Harness } from "../state/useHarness";

const edit = (step: number, lines: number) => ({
  call: { id: `c${step}`, name: "edit", arguments: {} },
  result: {
    tool_call_id: `c${step}`,
    tool_name: "edit",
    ok: true,
    output: `Edited \`a.py\` (+${lines} -0, snapshot=step_${step}).`,
    diff: `@@ -1,0 +1,${lines} @@\n${Array.from({ length: lines }, (_, i) => `+step ${step} line ${i}`).join("\n")}`,
  },
});

describe("the Changes tab", () => {
  it("shows the changed lines under each file, and folds in long ones", () => {
    const h = {
      mode: "code",
      activeSession: { id: "s", workspace_root: "/w" },
      snapshots: [1, 2].map((step_id) => ({ step_id, target_path: "/w/a.py", created_new: false })),
      timeline: [{ kind: "assistant", id: "a", notices: [], parts: [{ kind: "tools", items: [edit(1, 2), edit(2, 30)] }] }],
      live: null,
      refreshInspector: () => {},
    } as unknown as Harness;
    render(<DetailsPanel h={h} tab="changes" onSelectTab={() => {}} onClose={() => {}} />);
    // Default "By file" groups both edits under one card with total +32 -0
    expect(screen.getByText("1 file changed")).toBeInTheDocument();
    expect(screen.getByText("2×")).toBeInTheDocument();
    // Timeline view shows every edit's diff individually, folding long ones
    fireEvent.click(screen.getByRole("button", { name: "Timeline" }));
    expect(screen.getByText("step 1 line 1")).toBeInTheDocument();
    expect(screen.queryByText("step 2 line 29")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Show the changes \(\+30 -0\)/ }));
    expect(screen.getByText("step 2 line 29")).toBeInTheDocument();
  });
});
