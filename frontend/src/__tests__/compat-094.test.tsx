import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import saved from "../../../tests/fixtures/compat/0.9.4/browser/transcript.json";
import type { Attachment, StoredMessage } from "../api/client";
import { Conversation, type ConversationActions } from "../features/conversation/Conversation";
import { buildTimeline } from "../state/timeline";

/** What 0.9.4 itself saved and gave its interface, see make_fixtures.py beside the file */
const messages = saved.messages as unknown as StoredMessage[];
const loadAttachment = vi.fn(async (_: Attachment) => new Blob(["png"], { type: "image/png" }));
const actions: ConversationActions = { undoEdit: vi.fn(), resend: vi.fn(), resolvePermission: vi.fn(), loadAttachment };

/** Draw the chat, and unfold every step */
function open() {
  const { container } = render(
    <Conversation timeline={buildTimeline(messages)} live={null} project="/compat/project" canRewrite={false} actions={actions} empty={null} />,
  );
  for (const head of container.querySelectorAll<HTMLElement>(".fold.work > .fold-head")) fireEvent.click(head);
  const rows = [...container.querySelectorAll<HTMLElement>(".tool-row")];
  for (const row of rows) fireEvent.click(row.querySelector(".fold-head")!);
  return { container, rows };
}

beforeEach(() => {
  loadAttachment.mockClear();
  URL.createObjectURL = vi.fn(() => "blob:shot");
  URL.revokeObjectURL = vi.fn();
});

describe("a chat that 0.9.4 saved", () => {
  it("shows every browser step with what came back", () => {
    const { rows } = open();
    const steps = rows.filter((row) => /^(browser|Look at the page)/.test(row.textContent ?? ""));
    const calls = messages.flatMap((row) => row.message.tool_calls ?? []);
    expect(steps).toHaveLength(calls.filter((call) => ["browser", "inspect_page"].includes(call.name)).length);
    const said = steps.map((step) => step.querySelector(".tool-output")?.textContent ?? "");
    expect(said).not.toContain("");
    expect(said[0]).toContain('Page: "Fake" index.html');
    expect(said[1]).toContain('[1] button "Start"');
    expect(said[2]).toContain('Nothing matches target "Stop"');
    expect(within(steps[2]).getByText("failed")).toBeInTheDocument();
    expect(said[4]).toContain("PASSED: document.title === 'Fake'");
    expect(said[5]).toContain("Rendering: software");
    expect(said[6]).toContain("Inspected http://127.0.0.1:");
  });

  it("shows the pictures the model took, in the step that took them", async () => {
    const { rows } = open();
    const taken = messages.flatMap((row) => (row.message.role === "tool" ? (row.message.attachments ?? []) : []));
    expect(taken).toHaveLength(3);
    expect(await screen.findAllByAltText("browser.png")).toHaveLength(3);
    expect(loadAttachment.mock.calls.map(([item]) => item.id)).toEqual(taken.map((item) => item.id));
    const withPicture = rows.filter((row) => row.querySelector("img"));
    expect(withPicture.map((row) => row.querySelector(".tool-output")?.textContent?.split(",")[0])).toEqual(
      Array(3).fill("Screenshot of the visible part of the page"),
    );
  });

  it("shows what the finish check found in the browser as a mistake, and what the model read about it", () => {
    open();
    const line = screen.getByText("Checked in the browser: 1 problem");
    expect(line.closest(".verify-pill")).toHaveClass("fail");
    expect(line.closest("details")).toHaveTextContent("score is not a number (index.html line 2)");
  });
});
