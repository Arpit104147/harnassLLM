import { describe, expect, it } from "vitest";
import { parseFormula } from "../features/pictures/formula";
import { type Graph, graphSteps } from "../features/pictures/steps/graph";
import { sequenceSteps } from "../features/pictures/steps/sequence";
import { type SortMethod, sortSteps } from "../features/pictures/steps/sort";
import { type TreeNode, treeSteps } from "../features/pictures/steps/tree";
import { flowRows } from "../features/pictures/flowLayout";

/** The same numbers on every run */
let seed = 7;
const below = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
const list = (most: number) => Array.from({ length: 1 + below(most) }, () => below(40) - 10);
const sorted = (values: number[]) => [...values].sort((a, b) => a - b);

describe("sorting", () => {
  const methods: SortMethod[] = ["bubble", "insertion", "selection", "merge", "quick"];
  it.each(methods)("%s keeps the numbers and ends sorted", (method) => {
    for (let run = 0; run < 200; run++) {
      const values = list(12);
      const steps = sortSteps(values, method);
      for (const step of steps) {
        expect(sorted(step.values)).toEqual(sorted(values));
        // A place called final already holds what belongs there
        for (const i of step.done) expect(step.values[i]).toBe(sorted(values)[i]);
        expect(step.say).not.toBe("");
      }
      expect(steps[steps.length - 1].values).toEqual(sorted(values));
    }
  });

  it.each(["bubble", "insertion"] as const)("%s swaps once for every pair in the wrong order", (method) => {
    for (let run = 0; run < 100; run++) {
      const values = list(12);
      const wrong = values.flatMap((a, i) => values.slice(i + 1).filter((b) => a > b)).length;
      const steps = sortSteps(values, method);
      const swaps = steps.filter((s, i) => i && s.values.join() !== steps[i - 1].values.join()).length;
      expect(swaps).toBe(wrong);
    }
  });
});

describe("a search tree", () => {
  const all = (node: TreeNode | null): number[] => (node ? [...all(node.left), node.value, ...all(node.right)] : []);

  it("inserts and finds like a plain set of numbers", () => {
    for (let run = 0; run < 200; run++) {
      const values = list(20);
      const wanted = below(40) - 10;
      const added = treeSteps(values, { insert: wanted });
      expect(all(added[added.length - 1].tree)).toEqual(sorted([...new Set([...values, wanted])]));
      const found = treeSteps(values, { find: wanted });
      expect(found[found.length - 1].say.includes("Found it")).toBe(values.includes(wanted));
    }
  });

  it("walks in the four orders", () => {
    const seen = (walk: "in" | "pre" | "post" | "level") => treeSteps([50, 30, 70, 20, 40], { walk }).at(-1)!.visited;
    expect(seen("in")).toEqual([20, 30, 40, 50, 70]);
    expect(seen("pre")).toEqual([50, 30, 20, 40, 70]);
    expect(seen("post")).toEqual([20, 40, 30, 70, 50]);
    expect(seen("level")).toEqual([50, 30, 70, 20, 40]);
  });

  it("says which way it goes", () => {
    expect(treeSteps([50, 30], { insert: 45 }).map((s) => s.say)).toContain("45 is smaller than 50, so go left.");
    expect(treeSteps([50], { insert: 45 })[0].tree).toEqual({ value: 50, left: null, right: null });
  });
});

describe("stack, queue and list", () => {
  it("give out the right value", () => {
    const actions = [{ add: true, value: "D" }, { add: false }];
    expect(sequenceSteps("stack", ["A", "B"], actions).at(-1)!.items).toEqual(["A", "B"]);
    expect(sequenceSteps("queue", ["A", "B"], actions).at(-1)!.items).toEqual(["B", "D"]);
    expect(sequenceSteps("list", ["A", "B"], [{ add: false, value: "A" }]).at(-1)!.items).toEqual(["B"]);
    expect(sequenceSteps("stack", [], [{ add: false }]).at(-1)!.say).toContain("empty");
  });
});

describe("graphs", () => {
  function random(directed: boolean): Graph {
    const nodes = "ABCDEFG".slice(0, 3 + below(5)).split("");
    const edges = Array.from({ length: 2 + below(10) }, () => ({
      from: nodes[below(nodes.length)],
      to: nodes[below(nodes.length)],
      weight: 1 + below(9),
    }));
    return { nodes, edges, directed };
  }

  /** Every distance by trying every place in between */
  function distances({ nodes, edges, directed }: Graph, weighted: boolean) {
    const far = Object.fromEntries(nodes.map((a) => [a, Object.fromEntries(nodes.map((b) => [b, a === b ? 0 : Infinity]))]));
    for (const { from, to, weight } of edges) {
      const length = weighted ? weight! : 1;
      far[from][to] = Math.min(far[from][to], length);
      if (!directed) far[to][from] = Math.min(far[to][from], length);
    }
    for (const k of nodes) for (const i of nodes) for (const j of nodes) far[i][j] = Math.min(far[i][j], far[i][k] + far[k][j]);
    return far;
  }

  it("finds the shortest distances and a way of that length", () => {
    for (let run = 0; run < 200; run++) {
      const graph = random(run % 2 === 0);
      const [start, end] = [graph.nodes[0], graph.nodes[graph.nodes.length - 1]];
      const truth = distances(graph, true)[start];
      const all = graphSteps(graph, "shortest", start).at(-1)!;
      for (const node of graph.nodes) expect(all.far[node] ?? Infinity).toBe(truth[node]);
      const one = graphSteps(graph, "shortest", start, end).at(-1)!;
      const length = one.used.reduce((sum, i) => sum + graph.edges[i].weight!, 0);
      if (truth[end] === Infinity) expect(one.say).toContain("no way");
      else expect(length).toBe(truth[end]);
    }
  });

  it("reaches the nearest first, breadth first", () => {
    for (let run = 0; run < 200; run++) {
      const graph = random(run % 2 === 0);
      const truth = distances(graph, false)[graph.nodes[0]];
      const order = graphSteps(graph, "breadth", graph.nodes[0]).at(-1)!.visited;
      expect([...order].sort()).toEqual(graph.nodes.filter((n) => truth[n] < Infinity));
      expect(order.map((n) => truth[n])).toEqual(sorted(order.map((n) => truth[n])));
    }
  });

  it("goes deep first", () => {
    const edges = ["AB", "AC", "BD", "CD"].map(([from, to]) => ({ from, to }));
    const graph = { nodes: ["A", "B", "C", "D"], edges, directed: false };
    expect(graphSteps(graph, "depth", "A").at(-1)!.visited).toEqual(["A", "B", "D", "C"]);
    expect(graphSteps(graph, "breadth", "A").at(-1)!.visited).toEqual(["A", "B", "C", "D"]);
  });
});

it("puts a box of a flow chart below what leads to it, loops aside", () => {
  const edge = (from: number, to: number) => ({ from, to, label: "" });
  expect(flowRows(4, [edge(0, 1), edge(1, 2), edge(2, 0), edge(0, 2), edge(2, 3)])).toEqual([0, 1, 2, 3]);
});

describe("formulas of a graph", () => {
  const value = (text: string, x = 3) => parseFormula(text)?.run({ x, a: 2, b: 5, c: 1 });

  it.each([
    ["a*x^2 + 1", 19],
    ["-x^2", -9],
    ["2^3^2", 512],
    ["2x + b", 11],
    ["2(x+1)", 8],
    ["x/3*2", 2],
    ["sqrt(x^2 + 16)", 5],
    ["log(100) + ln(e) + abs(-x)", 6],
    ["sin(pi/2) + cos(0) + tan(0)", 2],
    ["x² - x**2 + exp(0)", 1],
    ["2^-1", 0.5],
  ])("%s", (text, expected) => expect(value(text)).toBeCloseTo(expected));

  it.each(["alert(1)", "x.constructor", "y + 1", "sin x", "(x", "x +", "", "x; 1", "constructor(x)"])(
    "does not read %j",
    (text) => expect(parseFormula(text)).toBeNull(),
  );
});
