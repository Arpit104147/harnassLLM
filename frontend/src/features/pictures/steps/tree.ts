import type { Step } from "./types";

export interface TreeNode {
  value: number;
  left: TreeNode | null;
  right: TreeNode | null;
}

export type TreeAction = { insert: number } | { find: number } | { walk: "in" | "pre" | "post" | "level" };

export type TreeStep = Step<{
  tree: TreeNode | null;
  at: number | null;
  visited: number[];
}>;

/** A binary search tree. A value that is already there is not added again. */
export function buildTree(values: number[]): TreeNode | null {
  let root: TreeNode | null = null;
  for (const value of values) root = insert(root, value);
  return root;
}

function insert(node: TreeNode | null, value: number): TreeNode {
  if (!node) return { value, left: null, right: null };
  if (value < node.value) return { ...node, left: insert(node.left, value) };
  if (value > node.value) return { ...node, right: insert(node.right, value) };
  return node;
}

export function walkOrder(root: TreeNode | null, how: "in" | "pre" | "post" | "level"): number[] {
  if (how === "level") {
    const queue = root ? [root] : [];
    for (let i = 0; i < queue.length; i++) {
      const { left, right } = queue[i];
      if (left) queue.push(left);
      if (right) queue.push(right);
    }
    return queue.map((node) => node.value);
  }
  if (!root) return [];
  const left = walkOrder(root.left, how);
  const right = walkOrder(root.right, how);
  if (how === "pre") return [root.value, ...left, ...right];
  if (how === "post") return [...left, ...right, root.value];
  return [...left, root.value, ...right];
}

const WALKS = { in: "In order", pre: "Root first", post: "Children first", level: "Level by level" };

export function treeSteps(values: number[], action?: TreeAction): TreeStep[] {
  const tree = buildTree(values);
  const step = (say: string, at: number | null = null, visited: number[] = [], shown = tree): TreeStep => ({
    tree: shown,
    at,
    visited,
    say,
  });
  if (!action) return [step("")];

  if ("walk" in action) {
    const order = walkOrder(tree, action.walk);
    return [
      step(`${WALKS[action.walk]}: watch which number is visited next.`),
      ...order.map((value, i) => step(`Visit ${value}.`, value, order.slice(0, i + 1))),
      step(`${WALKS[action.walk]}: ${order.join(", ")}.`, null, order),
    ];
  }

  const adding = "insert" in action;
  const value = adding ? action.insert : action.find;
  const steps = [step(`${adding ? "Insert" : "Find"} ${value}. Start at the top.`)];
  const path: number[] = [];
  let node = tree;
  while (node) {
    path.push(node.value);
    if (value === node.value) {
      const say = adding ? `${value} is already in the tree.` : `This is ${value}. Found it.`;
      steps.push(step(say, node.value, [...path]));
      return steps;
    }
    const side = value < node.value ? "left" : "right";
    const next: TreeNode | null = node[side];
    const size = value < node.value ? "smaller" : "bigger";
    steps.push(step(`${value} is ${size} than ${node.value}, so go ${side}.`, node.value, [...path]));
    if (!next) {
      steps.push(
        adding
          ? step(
              `There is room on the ${side} of ${node.value}, so ${value} goes there.`,
              value,
              [...path, value],
              insert(tree, value),
            )
          : step(`There is nothing on the ${side} of ${node.value}, so ${value} is not in the tree.`, null, [...path]),
      );
    }
    node = next;
  }
  if (!tree) steps.push(step(adding ? `The tree is empty, so ${value} is the top.` : "The tree is empty.", null, [], adding ? insert(null, value) : null));
  return steps;
}
