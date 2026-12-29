import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Markdown } from "../features/conversation/Markdown";
import { asText } from "../features/conversation/OldAnimation";

/** Chats from 0.8.7 to 0.9.0 can hold an animation. The feature is gone, but what it said stays readable. */
const old = {
  title: "How a queue works",
  shape: "row",
  places: [],
  things: [],
  ready: 2,
  steps: [
    { title: "Ann comes", say: "She stands at the end.", changes: [], put: { a: { kind: "box", x: 12.5 } } },
    { title: "Ann goes", say: "The first one leaves first.", changes: [] },
  ],
};
const block = `\`\`\`animation\n${JSON.stringify(old)}\n\`\`\``;

describe("an animation in an old chat", () => {
  it("shows what its steps said", () => {
    const { container } = render(<Markdown text={`Look:\n\n${block}\n\nDone.`} />);
    expect(screen.getByText("How a queue works")).toBeInTheDocument();
    expect(within(screen.getByRole("list")).getAllByRole("listitem").map((l) => l.textContent)).toEqual([
      "Ann comes: She stands at the end.",
      "Ann goes: The first one leaves first.",
    ]);
    expect(container.textContent).not.toContain("changes");
  });

  it("is copied as text", () => {
    expect(asText(block)).toBe("How a queue works\n\n1. Ann comes: She stands at the end.\n2. Ann goes: The first one leaves first.");
    expect(asText("No animation here.")).toBe("No animation here.");
  });

  it("leaves out one that cannot be read", () => {
    const { container } = render(<Markdown text={'Before.\n\n```animation\n{"title": "x"\n```\n\nAfter.'} />);
    expect(container.textContent).toBe("Before.After.");
  });
});
