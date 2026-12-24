import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Markdown } from "../features/conversation/Markdown";

const TREE = "Here:\n\n```picture\nkind: tree\nvalues: 50 30 70\ninsert: 40\n```\n\nDone.";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("a picture in an answer", () => {
  it("steps back and forth and says what happens", () => {
    render(<Markdown text={TREE} />);
    expect(screen.getByRole("img")).toHaveAccessibleName("Binary search tree of 50, 30, 70");
    const back = screen.getByRole("button", { name: "Back" });
    expect(back).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("40 is smaller than 50, so go left.")).toHaveAttribute("aria-live", "polite");
    fireEvent.click(back);
    expect(screen.getByText("Insert 40. Start at the top.")).toBeInTheDocument();
  });

  it("plays only when asked, and stops at the end", () => {
    vi.useFakeTimers();
    render(<Markdown text={TREE} />);
    act(() => void vi.advanceTimersByTime(20_000));
    expect(screen.getByText("1 of 4")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    for (let i = 0; i < 5; i++) act(() => void vi.advanceTimersByTime(1500));
    expect(screen.getByText("4 of 4")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument();
  });

  it("waits while the block is being written", () => {
    render(<Markdown text={"Look:\n\n```picture\nkind: tree\nvalues: 5"} writing />);
    expect(screen.getByRole("status")).toHaveTextContent("Drawing a picture");
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getByText("Look:")).toBeInTheDocument();
  });

  it("draws a closed block at once, also while the answer goes on", () => {
    render(<Markdown text={"```picture\nkind: timeline\n1947: Freedom\n```"} writing />);
    expect(screen.getByRole("img")).toHaveAccessibleName("Timeline. 1947: Freedom");
  });

  it("shows what it cannot read as text", () => {
    const { container } = render(<Markdown text={"```picture\nkind: rocket\n```"} />);
    expect(container.querySelector("pre")).toHaveTextContent("kind: rocket");
  });

  it("skips a copied skill example and draws the real block after it", () => {
    const two =
      "```picture\nkind: tree\nvalues: 42 17 68\ninsert: 29\n```\n\n" +
      "```picture\nkind: graph\nedges: A-B, A-C\nstart: A\nshow: breadth\n```";
    const { container } = render(
      <Markdown text={two} question="animate breadth first search from A on these edges: A-B, A-C" />,
    );
    const figures = screen.getAllByRole("img");
    expect(figures).toHaveLength(1);
    expect(figures[0]).toHaveAccessibleName(/^Graph/);
    expect(container.querySelector("pre")).toBeNull();
  });

  it("moves the curve with its slider", () => {
    const { container } = render(<Markdown text={"```picture\nkind: function\ny: a*x\na: -3 to 3\n```"} />);
    const before = container.querySelector("polyline")!.getAttribute("points");
    fireEvent.change(screen.getByRole("slider", { name: "a" }), { target: { value: "-2" } });
    expect(container.querySelector("polyline")!.getAttribute("points")).not.toBe(before);
  });
});

describe("a formula in an answer", () => {
  it("is drawn, and money is not", async () => {
    const { container } = render(<Markdown text={"Area: \\(\\pi r^2\\), price $5 and $10."} />);
    await waitFor(() => expect(container.querySelector(".katex")).not.toBeNull());
    expect(container.querySelectorAll(".katex")).toHaveLength(1);
    expect(container).toHaveTextContent("price $5 and $10.");
  });

  it("stays as written when it cannot be read", async () => {
    const { container } = render(<Markdown text={"$\\frac{1$ and $x$"} />);
    await waitFor(() => expect(container.querySelector(".katex")).not.toBeNull());
    expect(container).toHaveTextContent("$\\frac{1$ and");
  });

  it("does not take the money beside one that cannot be read for a formula", async () => {
    // The good formula loads the reader of formulas, which the second text must not get
    const { container } = render(<Markdown text={"So $x$.\n\nWrong: $\\frac{1$. A pen costs $5 and a book $10."} />);
    await waitFor(() => expect(container.querySelector(".katex")).not.toBeNull());
    expect(container.querySelectorAll(".katex, .katex-error")).toHaveLength(1);
    expect(container).toHaveTextContent("A pen costs $5 and a book $10.");
  });
});
