import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AnimationBlock } from "../features/animation/AnimationBlock";
import { type AnimationData, BOX, type Item, asText, boardAt, boxAt, layOut, sceneAt } from "../features/animation/scene";

const DATA: AnimationData = {
  title: "Virtual memory",
  shape: "row",
  places: [{ name: "Memory", picture: "memory" }, { name: "Swap", picture: "disk" }],
  things: [{ name: "Mail", picture: "mail", start: "Memory" }, { name: "Photo", picture: "nothing-like-this", start: "nowhere" }],
  steps: [
    { title: "Normal", say: "All apps are in memory.", changes: [{ do: "mark", what: "Mail", to: "", words: "open" }] },
    { title: "Full", say: "There is no room.", changes: [{ do: "value", what: "Memory", to: "", words: "100 %" }] },
    { title: "Out", say: "Mail goes to swap.", changes: [{ do: "move", what: "Mail", to: "Swap", words: "" }, { do: "send", what: "Memory", to: "Swap", words: "data" }] },
  ],
  ready: 3,
};
const code = (over: Partial<AnimationData> = {}) => JSON.stringify({ ...DATA, ...over });

describe("animation", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  const at = (data: AnimationData, step: number) =>
    sceneAt(data, step).pieces.filter((p) => p.seen).map((p) => `${p.id} ${p.place}`);

  it("keeps where things are, and how much is where", () => {
    expect(at(DATA, 0)).toEqual(["Mail#0 Memory"]);
    expect(sceneAt(DATA, 1).marks).toEqual([]);
    const last = sceneAt(DATA, 2);
    expect(at(DATA, 2)).toEqual(["Mail#0 Swap"]);
    expect([last.values.get("Memory"), [...last.moved], last.sends.length]).toEqual(["100 %", ["Mail#0"], 1]);
  });

  it("copies things and turns them into others, each from where it was", () => {
    const step = (...changes: AnimationData["steps"][0]["changes"]) => ({ title: "x", say: "y", changes });
    const change = (what: string, thing: string, to: string) => ({ do: what as "copy", what: thing, to, words: "" });
    const data = { ...DATA, steps: [step(change("copy", "Mail", "Swap")), step(change("turn", "Mail", "Photo")), step(change("remove", "Mail", ""))] };
    expect(at(data, 0)).toEqual(["Mail#0 Memory", "Mail#1 Swap"]);
    expect(at(data, 1)).toEqual(["Mail#0 Memory", "Photo#0 Swap"]);
    expect(at(data, 2)).toEqual(["Photo#0 Swap"]);
    // The new picture waits, unseen, where the old one stands
    expect(sceneAt(data, 0).pieces.find((p) => p.id === "Photo#0")).toMatchObject({ place: "Swap", seen: false });
    expect([...sceneAt(data, 1).moved]).toEqual(["Photo#0"]);
  });

  it("finds room for every tray and every box", () => {
    for (const shape of ["row", "circle", "tower"] as const) {
      for (let count = 1; count <= 5; count++) {
        const { width, height, spots } = layOut(count, shape);
        expect(spots).toHaveLength(count);
        for (const spot of spots) {
          expect(spot.x).toBeGreaterThanOrEqual(0);
          expect(spot.x + spot.width + 28).toBeLessThanOrEqual(width);
          expect(spot.y).toBeGreaterThan(60);
          expect(spot.y + 106).toBeLessThanOrEqual(height);
          for (let box = 0; box < 6; box++) {
            const at = boxAt(spot, box, 6);
            expect(at.x).toBeGreaterThanOrEqual(spot.x - 6);
            expect(at.x + BOX.width).toBeLessThanOrEqual(spot.x + spot.width + 28);
          }
        }
      }
    }
  });

  it("shows one step at a time, with buttons, parts and arrow keys", () => {
    render(<AnimationBlock code={code()} />);
    expect(screen.getByText("All apps are in memory.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument(); // one from before waits
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByRole("img", { name: "Full. There is no room." })).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("figure"), { key: "ArrowRight" });
    expect(screen.getByRole("button", { name: "Step 3: Out" })).toHaveAttribute("aria-current", "step");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Step 1: Normal" }));
    expect(screen.getByText("open")).toBeInTheDocument();
  });

  it("plays while it is being made, and waits for steps that are not drawn yet", () => {
    const { rerender } = render(<AnimationBlock code={code({ places: [], things: [], ready: 0 })} />);
    expect(screen.getByRole("status")).toHaveTextContent("Choosing what to draw");
    rerender(<AnimationBlock code={code({ ready: 1 })} />);
    act(() => vi.advanceTimersByTime(20_000));
    expect(screen.getByText("All apps are in memory.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Step 2: Full" })).toBeDisabled();
    rerender(<AnimationBlock code={code({ ready: 3 })} />);
    act(() => vi.advanceTimersByTime(4_000));
    expect(screen.getByText("There is no room.")).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(4_000));
    expect(screen.getByText("Mail goes to swap.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Play" })).toBeInTheDocument(); // the end
  });

  it("is copied as text, and says when it cannot be read", () => {
    expect(asText(`Look:\n\`\`\`animation\n${code()}\n\`\`\``)).toBe(
      "Look:\nVirtual memory\n\n1. Normal: All apps are in memory.\n2. Full: There is no room.\n3. Out: Mail goes to swap.",
    );
    render(<AnimationBlock code="{}" />);
    expect(screen.getByText("This animation cannot be read.")).toBeInTheDocument();
  });
});

/** What the app has calculated: only what is different in every step. */
const board = (count: number): AnimationData => ({
  title: "Sort",
  shape: "row",
  places: [],
  things: [],
  height: 200,
  ready: count,
  steps: Array.from({ length: count }, (_, i) => ({
    title: `Step ${i + 1}`,
    say: `Sentence ${i + 1}.`,
    changes: [],
    gone: i === 2 ? ["a"] : [],
    put: ([
      { a: { kind: "box", x: 10, y: 20, w: 40, h: 30, text: "7" }, "e:a-b": { kind: "line", x: 1, y: 1, x2: 50, y2: 1, text: "4", arrow: true } },
      { a: { kind: "box", x: 90, y: 20, w: 40, h: 30, text: "7", tone: "active" } },
    ] as Record<string, Item>[])[i] ?? {},
  })),
});

describe("drawing board", () => {
  it("keeps what did not change, moves what did, and takes away what is gone", () => {
    const data = board(4);
    expect([...boardAt(data, 0).keys()]).toEqual(["a", "e:a-b"]);
    expect(boardAt(data, 1).get("a")).toMatchObject({ x: 90, tone: "active" });
    expect([...boardAt(data, 3).keys()]).toEqual(["e:a-b"]);
    const { container } = render(<AnimationBlock code={JSON.stringify(data)} />);
    const box = container.querySelector<SVGGElement>(".board .box")!;
    expect(box.style.transform).toBe("translate(10px, 20px)");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    // The same element has moved, so everybody sees it move
    expect(container.querySelector(".board .box")).toBe(box);
    expect(box.style.transform).toBe("translate(90px, 20px)");
    expect(box).toHaveClass("tone-active");
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(container.querySelector(".board .box")).toBeNull();
    expect(container.querySelector(".line-label")).toHaveTextContent("4");
  });

  it("has a slider for many steps, and can go faster", () => {
    render(<AnimationBlock code={JSON.stringify(board(30))} />);
    expect(screen.queryByRole("button", { name: /^Step 1:/ })).toBeNull();
    fireEvent.change(screen.getByRole("slider", { name: "Step" }), { target: { value: "12" } });
    expect(screen.getByText("Sentence 12.")).toBeInTheDocument();
    expect(screen.getByText("12 / 30")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Speed 1" }));
    expect(screen.getByRole("button", { name: "Speed 1.5" })).toBeInTheDocument();
  });
});
