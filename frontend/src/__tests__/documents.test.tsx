import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { FileFacts } from "../api/client";
import { AttachmentList } from "../features/composer/AttachmentList";
import { Composer } from "../features/composer/Composer";
import { fileSize, sourceLine } from "../features/composer/fileFacts";
import { Conversation } from "../features/conversation/Conversation";
import { buildTimeline } from "../state/timeline";

const facts = (more: Partial<FileFacts> = {}): FileFacts => ({
  problem: "",
  kind: "document",
  pages: 12,
  tokens: 9234,
  use: "parts",
  fits_whole: true,
  why_not: "",
  ocr: "",
  ocr_pages: 0,
  ...more,
});

function composer(found: FileFacts) {
  const onSend = vi.fn();
  render(
    <Composer
      mode="chat"
      busy={false}
      placeholder="Message"
      modelMenu={null}
      webEnabled={false}
      terminalMode="advanced"
      canSeeImages={null}
      jobProblem={null}
      draft={null}
      unsent={{ current: { text: "", draftId: 0 } }}
      skills={[]}
      onFindSkill={async () => null}
      onFindFiles={async () => []}
      onToggleWeb={() => {}}
      onChangeTerminalMode={() => {}}
      onSend={onSend}
      onStop={() => {}}
      onSlash={() => {}}
      onInspectFile={async () => found}
    />,
  );
  const file = new File(["%PDF"], "report.pdf", { type: "application/pdf" });
  fireEvent.change(screen.getByLabelText("Add files"), { target: { files: [file] } });
  const enter = () => fireEvent.keyDown(screen.getByRole("textbox", { name: "Message" }), { key: "Enter" });
  return { onSend, file, enter };
}

describe("an attached file", () => {
  it("shows pages and tokens and lets the user choose", async () => {
    const { onSend, file, enter } = composer(facts());
    expect(await screen.findByText("12 pages, about 9,200 tokens")).toBeInTheDocument();
    const parts = screen.getByRole("button", { name: "Fitting pages" });
    const whole = screen.getByRole("button", { name: "Whole document" });
    expect(parts).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(whole);
    expect(whole).toHaveAttribute("aria-pressed", "true");
    enter();
    expect(onSend).toHaveBeenCalledWith("", { files: [file], uses: ["whole"] });
  });

  it("does not offer the whole document if it does not fit, and says why", async () => {
    const { onSend, file, enter } = composer(facts({ fits_whole: false, why_not: "Too long for this model." }));
    expect(await screen.findByText("Too long for this model.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Whole document" })).toBeDisabled();
    enter();
    expect(onSend).toHaveBeenCalledWith("", { files: [file] });
  });

  it("says why it cannot be read, and is not sent", async () => {
    const problem = "This file is damaged and cannot be read.";
    const { onSend, enter } = composer(facts({ problem, tokens: 0, pages: 0 }));
    expect(await screen.findByRole("alert")).toHaveTextContent(problem);
    enter();
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove report.pdf" }));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("keeps size and choice in the chat", () => {
    const item = { id: "a", name: "report.pdf", kind: "document" as const, mime: "", size: 1, path: "", pages: 1, tokens: 80 };
    render(<AttachmentList items={[{ ...item, use: "parts" }]} load={vi.fn()} />);
    expect(screen.getByText("1 page, about 80 tokens · fitting pages")).toBeInTheDocument();
    expect(fileSize(0, 12345)).toBe("about 12,000 tokens");
  });
});

describe("the line under an answer", () => {
  const source = {
    file: "report.pdf",
    unit: "page" as const,
    how: "found" as const,
    passages: [
      { place: "3", text: "The pump was checked." },
      { place: "7", text: "It costs 40 euros." },
      { place: "7", text: "Paid in May." },
    ],
  };

  it("names the places", () => {
    expect(sourceLine(source)).toBe("From report.pdf, pages 3 and 7");
    expect(sourceLine({ ...source, unit: "lines", how: "spread", passages: [{ place: "1–40", text: "" }] })).toBe(
      "From report.pdf, lines 1–40 (parts from all over it, because it is too long to read whole)",
    );
    const sections = [{ place: "Costs", text: "" }, { place: "", text: "" }];
    expect(sourceLine({ ...source, unit: "section", how: "beginning", passages: sections })).toBe(
      "From report.pdf, “Costs” and the beginning (its beginning)",
    );
  });

  it("is there after a reload and shows the passages on a click", () => {
    const row = (id: number, message: object) => ({ id, session_id: "s", turn_index: 1, is_archived: false, message });
    const timeline = buildTimeline([
      row(1, { role: "user", content: "what about the pump?", sources: [source] }),
      row(2, { role: "assistant", content: "It was checked.", sources: [] }),
    ] as unknown as Parameters<typeof buildTimeline>[0]);
    const actions = { resend: vi.fn(), undoEdit: vi.fn(), loadAttachment: vi.fn(), resolvePermission: vi.fn() };
    render(<Conversation timeline={timeline} live={null} project="/p" canRewrite={false} actions={actions as never} empty={null} />);
    const line = screen.getByRole("button", { name: "From report.pdf, pages 3 and 7" });
    expect(screen.queryByText(/It costs 40 euros/)).toBeNull();
    fireEvent.click(line);
    expect(screen.getByText(/It costs 40 euros\.\s+…\s+Paid in May\./)).toBeInTheDocument();
    expect(line).toHaveAttribute("aria-expanded", "true");
  });
});
