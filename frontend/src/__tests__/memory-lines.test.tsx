import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { SseEvent, StoredMessage } from "../api/client";
import { type MemoryNote, buildV049Methods } from "../api/v049";
import { Conversation, type ConversationActions } from "../features/conversation/Conversation";
import { applyTurnEvent, newTurn, withAnswer } from "../state/liveTurn";
import { type TimelineEntry, buildTimeline, newQuestion } from "../state/timeline";

const aNote = (memory_id: number, text: string, extra: Partial<MemoryNote> = {}): MemoryNote => ({
  memory_id, kind: "kept", project: true, text, why: "", ...extra,
});
const aMessage = (id: number, role: "user" | "assistant", content: string, memory_notes: MemoryNote[] = []): StoredMessage => ({
  id, session_id: "s1", turn_index: 1, is_archived: false,
  message: { role, content, thinking: "", skill_note: "", diff: "", routed_skill: "", memory_notes },
});
const show = (timeline: TimelineEntry[], actions: Partial<ConversationActions> = {}) =>
  render(
    <Conversation
      timeline={timeline}
      live={null}
      project="shop"
      canRewrite={false}
      actions={{ undoEdit: vi.fn(), resend: vi.fn(), resolvePermission: vi.fn(), loadAttachment: vi.fn(), ...actions }}
      empty={null}
    />,
  );
const lines = () => [...document.querySelectorAll(".memory-line")].map((line) => line.textContent);

describe("what the chat says about the memory", () => {
  it("stands in one line below its message, with Undo for each thing", async () => {
    const kept = [aNote(1, "orders.py returns 418"), aNote(2, "Never use tabs", { project: false })];
    const answerMemoryNote = vi.fn(async () => ({ done: true, text: "This is not remembered any more." }));
    show(buildTimeline([aMessage(7, "user", "Remember that …", kept), aMessage(8, "assistant", "OK.")]), { answerMemoryNote });
    expect(lines()).toEqual([
      "Remembered for this project:orders.py returns 418UndoAnd for all projects:Never use tabsUndo",
    ]);
    expect(document.querySelector(".user-message .memory-line")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Undo: Never use tabs" }));
    expect(await screen.findByText("This is not remembered any more.")).toHaveFocus(); // the button is gone
    expect(answerMemoryNote).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ memory_id: 2, messageId: 7 }), "undo");
    expect(screen.queryByRole("button", { name: "Undo: Never use tabs" })).toBeNull();
    expect(screen.getByRole("button", { name: "Undo: orders.py returns 418" })).toBeInTheDocument();
  });

  it("asks whether a pinned note is still true when its code changed", async () => {
    const note = aNote(3, "add returns a number", { kind: "changed", why: "calc.py changed" });
    const answerMemoryNote = vi.fn(async () => ({ done: true, text: "It stays as it is." }));
    show(buildTimeline([aMessage(7, "user", "Hello", [note])]), { answerMemoryNote });
    expect(lines()).toEqual([
      "A pinned note may be out of date, because calc.py changed:add returns a numberStill trueRemove",
    ]);
    expect(screen.getByRole("button", { name: "Remove: add returns a number" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Still true: add returns a number" }));
    await waitFor(() => expect(answerMemoryNote).toHaveBeenCalledWith(expect.anything(), "still_true"));
    expect(await screen.findByText("It stays as it is.")).toBeInTheDocument();
    expect(within(document.querySelector<HTMLElement>(".memory-line")!).queryByRole("button")).toBeNull();
  });

  it("keeps the button when the server could not be asked", async () => {
    const answerMemoryNote = vi.fn(async () => Promise.reject(new Error("The app does not answer.")));
    show(buildTimeline([aMessage(7, "user", "x", [aNote(1, "Never use tabs")])]), { answerMemoryNote });
    fireEvent.click(screen.getByRole("button", { name: "Undo: Never use tabs" }));
    expect(await screen.findByText("The app does not answer.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Undo: Never use tabs" })).toBeInTheDocument();
  });

  it("says nothing when nothing was kept, and cuts a long text", () => {
    const { unmount } = show(buildTimeline([aMessage(7, "user", "Hello"), aMessage(8, "assistant", "Hi.")]));
    expect(lines()).toEqual([]);
    unmount();
    const long = "word ".repeat(60).trim();
    show(buildTimeline([aMessage(7, "user", "x", [aNote(1, long)])]), { answerMemoryNote: vi.fn() });
    expect(screen.getByTitle(long).textContent).toHaveLength(120);
  });

  it("comes with the answer in progress, below the question or the answer it belongs to", () => {
    const say = (of: "question" | "answer", id: number, ...notes: MemoryNote[]): SseEvent => ({
      type: "memory", data: { message_id: id, of, notes },
    });
    let turn = newTurn(new AbortController(), [newQuestion("Before"), newQuestion("Never use tabs")], 0);
    turn = applyTurnEvent(turn, say("question", 7, aNote(1, "Never use tabs")), 1);
    expect(turn.timeline.map((e) => (e.kind === "user" ? e.memory?.map((n) => [n.messageId, n.text]) : null))).toEqual([
      undefined, [[7, "Never use tabs"]],
    ]);
    expect(withAnswer(turn)).toBe(turn.timeline); // the answer is still empty
    turn = applyTurnEvent(turn, say("answer", 9, aNote(2, "Fixed and tested: calc.py: x")), 2);
    turn = applyTurnEvent(turn, { type: "test_check", data: { good: true, for_user: "It is repaired." } }, 3);
    const [, , answer] = turn.timeline;
    expect(answer.kind === "assistant" && answer.memory?.map((n) => n.messageId)).toEqual([9]);
  });

  it("belongs to the message that has it, when an answer is made of several", () => {
    const [, answer] = buildTimeline([
      aMessage(7, "user", "Fix it"), aMessage(8, "assistant", "One."), aMessage(9, "assistant", "Two.", [aNote(2, "Fixed")]),
      aMessage(10, "assistant", "Three."),
    ]);
    expect(answer.kind === "assistant" && answer.memory).toEqual([{ ...aNote(2, "Fixed"), messageId: 9 }]);
  });

  it("asks the server with the message it stands below", async () => {
    const req = vi.fn();
    void buildV049Methods(req, vi.fn()).answerMemoryNote(3, 7, "remove");
    expect(req).toHaveBeenCalledWith("/memories/3/answer", { method: "POST", body: '{"message_id":7,"do":"remove"}' });
  });
});
