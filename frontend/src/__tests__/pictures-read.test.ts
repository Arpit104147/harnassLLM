import { describe, expect, it } from "vitest";
import { type Picture, readPicture } from "../features/pictures/read";
import { prepareMath } from "../features/pictures/math";

const SLOPPY: [string, Partial<Picture> | Record<string, unknown>][] = [
  ["kind: tree\nvalues: 50 30 70 20 40\ninsert: 45", { kind: "tree", values: [50, 30, 70, 20, 40], action: { insert: 45 } }],
  ["Values = [50, 30, 70]\nKind = Tree\nfind = 30", { kind: "tree", action: { find: 30 } }],
  ["kind: BST, values: 5,3,8, walk: inorder", { kind: "tree", values: [5, 3, 8], action: { walk: "in" } }],
  ["- kind: binary search tree\n- values: 2 1 3", { kind: "tree", action: undefined }],
  ["kind: bubble sort\nvalues: 5, 2, 9, 1", { kind: "sort", by: "bubble" }],
  ["kind: sort        values: 5 2 9 1             by: quicksort", { kind: "sort", by: "quick" }],
  ["KIND: Sort\nVALUES: 3 1 2", { kind: "sort", values: [3, 1, 2], by: undefined }],
  ["kind: stack\nvalues: A B C\ndo: push D, pop", { kind: "sequence", type: "stack", values: ["A", "B", "C"] }],
  ["kind: queue\nvalues: red car, bus\ndo: add bike then take", { type: "queue", values: ["red car", "bus"] }],
  ["kind: linked list\n1. values: 1 2\n2. do: add 3, remove 1", { type: "list" }],
  ["kind: graph\nedges: A-B 4, A-C 2\nB-D 5\nstart: a\nend: d\nshow: Dijkstra", { kind: "graph", start: "A", end: "D", show: "shortest" }],
  ["kind: graph\nedges: A->B, B->C\nshow: BFS", { kind: "graph", show: "breadth" }],
  ["kind: flowchart\n- Start -> Is it even?\n- Is it even? -yes-> Print even\n- Is it even? -- no --> Print odd", { kind: "flow" }],
  ["kind: flow\nA --> B -->|ok| C", { boxes: ["A", "B", "C"] }],
  ["kind: timeline\n1947: India becomes independent\n- 1950 - The constitution", { kind: "timeline" }],
  ["kind: function\ny = a*x^2 + 1\nx: -5 .. 5\na: -3 to 3", { kind: "function", text: "a*x^2 + 1", x: [-5, 5], sliders: [{ name: "a", from: -3, to: 3 }] }],
  ["kind: plot\ny: sin(x)", { kind: "function", x: [-10, 10] }],
  ["kind: chart\ntype: line\ntitle: Sales: 2025\nMon: 4\nTue: 7", { kind: "chart", type: "line", title: "Sales: 2025" }],
  ["kind: bar chart\nApples = 40%\nPears: 1,200", { type: "bar", bars: [{ label: "Apples", value: 40 }, { label: "Pears", value: 1200 }] }],
  ["kind: line chart\nMon: 21°C\nTue 24°C", { type: "line", bars: [{ label: "Mon", value: 21 }, { label: "Tue", value: 24 }] }],
  ["kind: stack\nvalues: empty\ndo: push A, B, C, pop", { type: "stack", values: [], actions: [{ add: true, value: "A" }, { add: true, value: "B" }, { add: true, value: "C" }, { add: false }] }],
  ["values: 1 2 3\nkind: list", { type: "list", actions: [] }],
];

describe("reading a picture", () => {
  it.each(SLOPPY)("reads %j", (text, expected) => expect(readPicture(text)).toMatchObject(expected));

  it.each([
    "",
    "just some words",
    "kind: rocket\nvalues: 1 2",
    "kind: tree\nvalues: apples",
    `kind: tree\nvalues: ${Array.from({ length: 32 }, (_, i) => i).join(" ")}`,
    "kind: sort\nvalues: 1 2 3 4 5 6 7 8 9 10 11 12 13",
    "kind: sort\nvalues: 2 1\nby: magic",
    "kind: graph\nedges: everything to everything",
    "kind: graph\nedges: A-B -4\nshow: shortest",
    "kind: graph\nedges: A-B\nstart: Z",
    "kind: stack\nvalues: A\ndo: explode",
    "kind: flow\nfirst this, then that",
    "kind: function\ny: alert(1)",
    "kind: function\ny: x\nx: 5 to -5",
    "kind: chart\nMon: many",
  ])("leaves %j as text", (text) => expect(readPicture(text)).toBeNull());

  it.each([
    ["kind: tree\nvalues: 42 17 68\ninsert: 29", "animate an inorder walk of the tree 5 2 8 1 3"],
    ["kind: tree\nvalues: 50 30 70\ninsert: 40", "animate an inorder walk of the tree 5 2 8 1 3"],
    ["kind: tree\nvalues: 42 17 68", "animate breadth first search from A on these edges: A-B, A-C"],
    ["kind: flow\nStep 1 -> Condition?\nCondition? -yes-> Step 2", "draw a flow chart for logging in to a website"],
    ["kind: flow\nStart -> Even?\nEven? -yes-> Halve", "draw a flow chart for logging in to a website"],
    ["kind: stack\ndo: push 10, push 20, pop", "show me how a stack works: push A, B and C, then pop"],
    ["kind: stack\nvalues: A B\ndo: push C, pop", "draw a stack where 1 and 2 go in and 2 comes out"],
  ])("ignores a copied skill example when the question asked for something else (%#)", (block, ask) => {
    expect(readPicture(block, ask)).toBeNull();
  });

  it.each([
    ["kind: sort\nvalues: 8 3 6 1\nby: merge", "show me how merge sort works"],
    ["kind: tree\nvalues: 42 17 68\ninsert: 29", "show me how a binary search tree works"],
    ["kind: tree\nvalues: 42 17 68\ninsert: 29", "Show this as a picture."],
    ["kind: flow\nStart -> Even?\nEven? -yes-> Halve", "make a flowchart for checking if a number is even"],
  ])("keeps sample values when the question gave none or asked for that topic (%#)", (block, ask) => {
    expect(readPicture(block, ask)).not.toBeNull();
  });
});

describe("formulas in a text", () => {
  it.each([
    "It costs $5 and $10.",
    "The shirt costs $20",
    "US$ 5 or US$10",
    "from $5-$10",
    "`$x$` and ``a $b$`` stay code",
    "```sh\necho $HOME $PATH\n```",
    "    echo $a$b",
    "see https://example.com/$a$",
    "a \\$x\\$ by hand",
  ])("leaves %j as it is", (text) => expect(prepareMath(text)).toEqual({ text, math: false }));

  it("knows all four ways to write one", () => {
    expect(prepareMath("so $x^2$ is")).toEqual({ text: "so $x^2$ is", math: true });
    expect(prepareMath("so \\(x^2\\) is").text).toBe("so $x^2$ is");
    expect(prepareMath("\\[ a+b \\]").text).toBe("$$\na+b\n$$");
    expect(prepareMath("Then:\n$$E = mc^2$$\nDone").text).toBe("Then:\n$$\nE = mc^2\n$$\nDone");
    expect(prepareMath("- item\n  \\[\n  y\n  \\]").text).toBe("- item\n  $$\n  y\n  $$");
  });

  it("keeps money beside a formula as money", () => {
    expect(prepareMath("$x$ costs $5 and $10").text).toBe("$x$ costs \\$5 and \\$10");
  });

  it("shows what cannot be drawn as it was written", () => {
    const fits = (tex: string) => !tex.includes("\\bad");
    expect(prepareMath("$\\bad_1$ and $y$", fits).text).toBe("\\$\\\\bad\\_1\\$ and $y$");
    expect(prepareMath("\\(\\bad\\)", fits)).toEqual({ text: "\\(\\bad\\)", math: false });
  });
});
