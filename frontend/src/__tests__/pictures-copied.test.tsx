import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Conversation } from "../features/conversation/Conversation";
import { isCopied } from "../features/pictures/copied";
import { readPicture } from "../features/pictures/read";
import { type TimelineEntry, buildTimeline } from "../state/timeline";
import SKILL from "../../../backend/harnass/builtin_skills/show-it/SKILL.md?raw";

const EXAMPLES = [...SKILL.matchAll(/```picture\n([\s\S]*?)\n```/g)].map((m) => m[1]);
const example = (kind: string) => EXAMPLES.find((e) => e.startsWith(`kind: ${kind}`))!;
const copied = (block: string, question?: string) => isCopied(readPicture(block)!, question);

afterEach(cleanup);

describe("a copied example of the skill", () => {
  it("is known for every kind in the skill", () => {
    expect(EXAMPLES).toHaveLength(8);
    const others: Record<string, string> = {
      tree: "insert 25 into the search tree 50 30 70",
      sort: "sort 5 1 4 2 with bubble sort",
      stack: "show a stack: push A, B and C, then pop",
      graph: "breadth first search from A on A-B, A-C",
      flow: "draw a flow chart for logging in to a website",
      timeline: "draw a timeline: 1857 revolt, 1885 Congress founded",
      function: "plot sin(x) from -6 to 6",
      chart: "make a bar chart of apples 5, pears 3",
    };
    for (const [kind, question] of Object.entries(others)) expect([kind, copied(example(kind), question)]).toEqual([kind, true]);
  });

  it.each([
    ["tree", "animate an inorder walk of a binary tree"],
    ["tree", "show me how 25 gets inserted into a binary search tree"],
    ["tree", "animate breadth first search from A on these edges: A-B, A-C"],
    ["tree", "make a bar chart of apples 5, pears 3"],
    ["sort", "show me a queue where Tom, Ann and Bob wait"],
    ["stack", "draw a stack where 1 and 2 go in and 2 comes out"],
    ["stack", "show me how a stack holds Tom, Ann and Bob"],
    ["graph", "draw the shortest path from A to D"],
    ["function", "plot y = x^2 - 4"],
    ["function", "plot x^2 + 1"],
  ])("%s is left out for %j", (kind, question) => expect(copied(example(kind), question)).toBe(true));

  // The question has no values of its own, so the ones of the example are as good as any
  it.each([
    ["sort", "show me how bubble sort works with 4 numbers"],
    ["sort", "show me how merge sort works, for class 10"],
    ["sort", "show me how quick sort works in 3 steps with 4 numbers"],
    ["tree", "show me how a binary search tree works"],
    ["tree", "show me how 29 gets inserted into a binary search tree"],
    ["tree", "insert 29 into the search tree 42 17 68"],
    ["tree", "show me how it works"],
    ["stack", "show me how push and pop work on a stack"],
    ["stack", "show me how a stack works in C"],
    ["stack", "show me a stack where I push X and pop it"],
    ["graph", "show me how Dijkstra and BFS walk through a graph"],
    ["graph", "Show me how Breadth-First Search works"],
    ["function", "plot a parabola"],
    ["function", "plot x² - 1"],
    ["chart", "show me an example of a bar chart"],
    ["flow", "show me an example of a flow chart"],
  ])("%s is kept for %j", (kind, question) => expect(copied(example(kind), question)).toBe(false));

  it("is no matter when the model draws something of its own", () => {
    expect(copied("kind: stack\ndo: push 10, push 20, pop", "show me how push and pop work")).toBe(false);
    expect(copied("kind: flow\nStart -> Password right?", "draw a flow chart for logging in")).toBe(false);
    expect(copied(example("tree"))).toBe(false);
  });
});

describe("an answer whose picture was copied", () => {
  const block = (text: string) => `Here it is:\n\n\`\`\`picture\n${text}\n\`\`\``;
  const chat = (...texts: string[]) =>
    buildTimeline(
      texts.map((content, i) => ({
        id: i + 1,
        session_id: "s",
        turn_index: i,
        is_archived: false,
        message: { role: i % 2 ? "assistant" : "user", content },
      })) as unknown as Parameters<typeof buildTimeline>[0],
    );
  const resend = vi.fn();
  const show = (timeline: TimelineEntry[], canRewrite = true) =>
    render(
      <Conversation
        timeline={timeline}
        live={null}
        project=""
        canRewrite={canRewrite}
        actions={{ undoEdit: vi.fn(), resend, resolvePermission: vi.fn(), loadAttachment: vi.fn() } as never}
        empty={null}
      />,
    );
  const NOTE = /^The model copied an example/;

  it("says that it is left out, and can be asked again", () => {
    const timeline = chat("animate breadth first search on A-B, A-C", block(example("tree")));
    show(timeline);
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getByText(NOTE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Draw it again" }));
    expect(resend).toHaveBeenCalledWith(timeline[0], "animate breadth first search on A-B, A-C");
  });

  it("says nothing if the right picture is there too", () => {
    const both = `${block(example("tree"))}\n\n${block("kind: graph\nedges: A-B, A-C\nshow: breadth")}`;
    show(chat("animate breadth first search on A-B, A-C", both));
    expect(screen.getByRole("img")).toHaveAccessibleName(/^Graph/);
    expect(screen.queryByText(NOTE)).toBeNull();
  });

  it("looks at the question before when somebody pressed Show it", () => {
    show(chat("sort 5 1 4 2 for me", "1 2 4 5", "Show this as a picture.", block(example("sort"))));
    expect(screen.getByText(NOTE)).toBeInTheDocument();
  });

  it("only says so where an answer cannot be asked again", () => {
    show(chat("animate breadth first search on A-B, A-C", block(example("tree"))), false);
    expect(screen.getByText(NOTE)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Draw it again" })).toBeNull();
  });
});
