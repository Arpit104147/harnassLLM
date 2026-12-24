import type { FlowEdge } from "./read";

/** The row of each box: below every box that leads to it, loops back aside. */
export function flowRows(count: number, edges: FlowEdge[]): number[] {
  const state = new Array<number>(count).fill(0);
  const forward: FlowEdge[] = [];
  const order: number[] = [];
  const visit = (box: number) => {
    state[box] = 1;
    for (const edge of edges.filter((e) => e.from === box)) {
      if (state[edge.to] === 1) continue; // it goes back up
      forward.push(edge);
      if (state[edge.to] === 0) visit(edge.to);
    }
    state[box] = 2;
    order.unshift(box);
  };
  for (let box = 0; box < count; box++) if (!state[box]) visit(box);

  const rows = new Array<number>(count).fill(0);
  for (const box of order) {
    for (const edge of forward.filter((e) => e.from === box)) {
      rows[edge.to] = Math.max(rows[edge.to], rows[box] + 1);
    }
  }
  return rows;
}

/** Break a text into lines of about `most` letters. */
export function wrap(text: string, most: number): string[] {
  const lines: string[] = [];
  for (const word of text.split(/\s+/)) {
    for (let at = 0; at < word.length; at += most) {
      const part = word.slice(at, at + most);
      const last = lines[lines.length - 1];
      if (at === 0 && last !== undefined && last.length + 1 + part.length <= most) lines[lines.length - 1] = `${last} ${part}`;
      else lines.push(part);
    }
  }
  return lines;
}
