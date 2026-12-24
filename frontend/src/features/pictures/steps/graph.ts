import type { Step } from "./types";

export interface Edge {
  from: string;
  to: string;
  weight?: number;
}
export interface Graph {
  nodes: string[];
  edges: Edge[];
  directed: boolean;
}
export type Search = "breadth" | "depth" | "shortest";

export type GraphStep = Step<{
  at: string | null;
  visited: string[];
  /** Edges of the way so far, as places in `edges` */
  used: number[];
  /** Distances from the start, only for the shortest way */
  far: Record<string, number>;
}>;

interface Way {
  to: string;
  edge: number;
  weight: number;
}

function neighbours(graph: Graph, node: string): Way[] {
  const found: Way[] = [];
  graph.edges.forEach(({ from, to, weight = 1 }, edge) => {
    if (from === node) found.push({ to, edge, weight });
    else if (to === node && !graph.directed) found.push({ to: from, edge, weight });
  });
  return found.sort((a, b) => a.to.localeCompare(b.to, "en", { numeric: true }));
}

export function graphSteps(graph: Graph, search: Search, start: string, end?: string): GraphStep[] {
  const visited: string[] = [];
  const used: number[] = [];
  const far: Record<string, number> = {};
  const steps: GraphStep[] = [];
  const show = (say: string, at: string | null = null) =>
    steps.push({ at, visited: [...visited], used: [...used], far: { ...far }, say });
  const list = (names: string[]) => names.join(", ");

  if (search === "shortest") shortest(graph, start, end, { visited, used, far, show });
  else if (search === "depth") {
    show(`Depth first from ${start}: go as far as possible, then step back.`);
    const go = (node: string) => {
      visited.push(node);
      show(`Visit ${node}.`, node);
      for (const { to, edge } of neighbours(graph, node)) {
        if (visited.includes(to)) continue;
        used.push(edge);
        show(`Go from ${node} to ${to}.`, node);
        go(to);
        show(`Step back to ${node}.`, node);
      }
    };
    go(start);
    show(`Done. Visited in this order: ${list(visited)}.`);
  } else {
    show(`Breadth first from ${start}: the nearest ones come first.`);
    visited.push(start);
    const queue = [start];
    while (queue.length) {
      const node = queue.shift()!;
      const found: string[] = [];
      for (const { to, edge } of neighbours(graph, node)) {
        if (visited.includes(to)) continue;
        visited.push(to);
        used.push(edge);
        queue.push(to);
        found.push(to);
      }
      show(
        found.length ? `From ${node}, reach ${list(found)}.` : `Nothing new is next to ${node}.`,
        node,
      );
    }
    show(`Done. Reached in this order: ${list(visited)}.`);
  }
  return steps;
}

function shortest(
  graph: Graph,
  start: string,
  end: string | undefined,
  { visited, used, far, show }: {
    visited: string[];
    used: number[];
    far: Record<string, number>;
    show: (say: string, at?: string | null) => void;
  },
): void {
  const by: Record<string, { from: string; edge: number }> = {};
  far[start] = 0;
  show(`Shortest way from ${start}${end ? ` to ${end}` : ""}. ${start} is 0 away from itself.`, start);
  for (;;) {
    const node = Object.keys(far)
      .filter((n) => !visited.includes(n))
      .sort((a, b) => far[a] - far[b] || a.localeCompare(b))[0];
    if (node === undefined) break;
    visited.push(node);
    if (by[node]) used.push(by[node].edge);
    if (node === end) break;
    const better: string[] = [];
    for (const { to, edge, weight } of neighbours(graph, node)) {
      const length = far[node] + weight;
      if (visited.includes(to) || length >= (far[to] ?? Infinity)) continue;
      far[to] = length;
      by[to] = { from: node, edge };
      better.push(`${to} is now ${length}`);
    }
    const say = better.length ? `${better.join(", ")}.` : "No way gets shorter from here.";
    show(`${node} is the nearest one left, ${far[node]} away. ${say}`, node);
  }
  if (!end) return show("Done. Each number is the shortest distance.");
  if (!(end in far)) return show(`There is no way from ${start} to ${end}.`);
  const path = [end];
  used.length = 0;
  while (path[0] !== start) {
    used.push(by[path[0]].edge);
    path.unshift(by[path[0]].from);
  }
  show(`The shortest way is ${path.join(", ")}: ${far[end]} long.`, end);
}
