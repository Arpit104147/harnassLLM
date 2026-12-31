import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { StoredMessage } from "../api/client";
import { Conversation, type ConversationActions } from "../features/conversation/Conversation";
import { buildTimeline } from "../state/timeline";

const MARK = "[Result of the agents that worked for this chat, written by the app.]";
const row = (id: number, message: Partial<StoredMessage["message"]>) =>
  ({ id, session_id: "s", turn_index: 1, is_archived: false, message: { role: "user", content: "", ...message } }) as StoredMessage;

function show(result: string, actions: Partial<ConversationActions> = {}) {
  const rows = [
    row(1, { content: "Plan it:\n- a\n- b", skill_note: "[TASKS]\n1. a\n2. b" }),
    row(2, { role: "assistant", content: "TASKS: 1 done, 2 open", model_id: "m" }),
    row(3, { name: "agents_goal", content: "Goal for the agents: Build it" }),
    row(4, { role: "assistant", name: "agents_result", content: `${MARK}\n\n${result}` }),
  ];
  const all = { undoEdit: vi.fn(), resend: vi.fn(), resolvePermission: vi.fn(), loadAttachment: vi.fn(), ...actions };
  render(<Conversation timeline={buildTimeline(rows)} live={null} project="p" canRewrite={false} actions={all} empty={null} />);
}

describe("the result of the agents in the chat", () => {
  it("is one card with the goal, how each agent ended and its words", () => {
    show("**The agents are done.** 1 agent, 3 s.\n\n1. **Developer**, Routes: done, merged into the project.\n   > “All routes work.”");
    const card = screen.getByRole("region", { name: "Result of the agents" });
    expect(card).toHaveTextContent("Build it");
    expect(card).toHaveTextContent("Developer, Routes: done, merged into the project.");
    expect(card.querySelector("blockquote")).toHaveTextContent("“All routes work.”");
    expect(document.body).not.toHaveTextContent("written by the app");
    expect(screen.queryByText("Goal for the agents: Build it")).toBeNull(); // not a second message
    expect(screen.queryByRole("button", { name: "Open the Tasks tab" })).toBeNull();
    // The answer before it still shows its list of tasks
    expect(screen.getByRole("region", { name: "Tasks" })).toBeInTheDocument();
  });

  it("leads to Keep and Discard when work waits on a branch, and can be branched from", () => {
    const openTasks = vi.fn();
    const fork = vi.fn();
    show("**The agents were cancelled.**\n\nNot merged, and waiting on a branch: `b` (agent 1). Keep and Discard are in the Tasks tab, under Agents.", { openTasks, fork });
    fireEvent.click(screen.getByRole("button", { name: "Open the Tasks tab" }));
    expect(openTasks).toHaveBeenCalled();
    const branch = screen.getAllByRole("button", { name: "Branch from here" }).at(-1)!;
    fireEvent.click(branch);
    expect(fork).toHaveBeenCalledWith(4);
  });
});
