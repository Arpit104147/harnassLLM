import { Svg } from "./Svg";
import { type TreeAction, type TreeNode, buildTree, treeSteps, walkOrder } from "./steps/tree";
import { Player } from "./Player";

const COLUMN = 36;
const ROW = 52;

interface Place {
  x: number;
  y: number;
}

/** Each value gets its own column, in order, so no two circles can overlap. */
function places(tree: TreeNode | null): Map<number, Place> {
  const order = new Map(walkOrder(tree, "in").map((value, i) => [value, i]));
  const found = new Map<number, Place>();
  const visit = (node: TreeNode | null, depth: number) => {
    if (!node) return;
    found.set(node.value, { x: order.get(node.value)! * COLUMN + 24, y: depth * ROW + 24 });
    visit(node.left, depth + 1);
    visit(node.right, depth + 1);
  };
  visit(tree, 0);
  return found;
}

export function Tree({ values, action }: { values: number[]; action?: TreeAction }) {
  const steps = treeSteps(values, action);
  // The room of the finished tree, so nothing jumps when a value is added
  const final = places(steps[steps.length - 1].tree ?? buildTree(values));
  const width = Math.max(200, final.size * COLUMN + 12);
  const height = Math.max(...[...final.values()].map((p) => p.y), 24) + 24;
  return (
    <Player
      steps={steps}
      draw={(step) => {
        const lines: React.ReactNode[] = [];
        const circles: React.ReactNode[] = [];
        const visit = (node: TreeNode | null, parent?: Place) => {
          if (!node) return;
          const here = final.get(node.value)!;
          if (parent) lines.push(<line key={node.value} className="picture-line" x1={parent.x} y1={parent.y} x2={here.x} y2={here.y} />);
          const state = node.value === step.at ? "now" : step.visited.includes(node.value) ? "seen" : "";
          circles.push(
            <g key={node.value} className={`picture-node ${state}`}>
              <circle cx={here.x} cy={here.y} r={16} />
              <text x={here.x} y={here.y}>
                {node.value}
              </text>
            </g>,
          );
          visit(node.left, here);
          visit(node.right, here);
        };
        visit(step.tree, undefined);
        return (
          <Svg width={width} height={height} label={`Binary search tree of ${walkOrder(step.tree, "level").join(", ")}`}>
            {lines}
            {circles}
          </Svg>
        );
      }}
    />
  );
}
