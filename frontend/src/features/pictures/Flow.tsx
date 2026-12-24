import type { FlowEdge } from "./read";
import { flowRows, wrap } from "./flowLayout";
import { ArrowHead, Svg } from "./Svg";

const WIDE = 140;
const GAP = 20;
const LINE = 15;
const BETWEEN = 40;
// Room on both sides for the arrows that go around
const SIDE = 44;

export function Flow({ boxes, edges }: { boxes: string[]; edges: FlowEdge[] }) {
  const rows = flowRows(boxes.length, edges);
  const texts = boxes.map((text) => wrap(text, 19));
  const byRow = Array.from({ length: Math.max(...rows) + 1 }, (_, row) =>
    boxes.map((_, i) => i).filter((i) => rows[i] === row),
  );
  const width = Math.max(...byRow.map((r) => r.length * (WIDE + GAP) - GAP)) + SIDE * 2;
  const place: { x: number; y: number; h: number }[] = [];
  let top = 8;
  for (const row of byRow) {
    const tall = Math.max(...row.map((i) => texts[i].length)) * LINE + 16;
    row.forEach((box, i) => {
      const x = width / 2 + (i - (row.length - 1) / 2) * (WIDE + GAP);
      place[box] = { x, y: top, h: tall };
    });
    top += tall + BETWEEN;
  }

  const label = edges.map((e) => `${boxes[e.from]} ${e.label ? `${e.label}: ` : "then "}${boxes[e.to]}`);
  return (
    <Svg width={width} height={top - BETWEEN + 8} label={`Flow chart. ${label.join(". ")}`}>
      {edges.map((edge, i) => {
        const a = place[edge.from];
        const b = place[edge.to];
        let path: string;
        let at: { x: number; y: number };
        let head: { x: number; y: number; dx: number; dy: number };
        if (rows[edge.to] === rows[edge.from] + 1) {
          const [x1, y1, x2, y2] = [a.x, a.y + a.h, b.x, b.y];
          path = `M${x1} ${y1} C${x1} ${y1 + 22} ${x2} ${y2 - 22} ${x2} ${y2}`;
          at = { x: x1 + (x2 - x1) * 0.3 + (x2 < x1 ? -14 : 14), y: y1 + 14 };
          head = { x: x2, y: y2, dx: 0, dy: 1 };
        } else {
          // Around the side: back up, or past rows in between
          const side = (a.x + b.x) / 2 < width / 2 ? -1 : 1;
          const [x1, y1] = [a.x + (side * WIDE) / 2, a.y + a.h / 2];
          const [x2, y2] = [b.x + (side * WIDE) / 2, b.y + b.h / 2];
          const out = side < 0 ? Math.min(x1, x2) - 34 : Math.max(x1, x2) + 34;
          path = `M${x1} ${y1} C${out} ${y1} ${out} ${y2} ${x2} ${y2}`;
          at = { x: x1 + side * 18, y: y1 - 8 };
          head = { x: x2, y: y2, dx: -side, dy: 0 };
        }
        return (
          <g key={i}>
            <path className="picture-line" d={path} />
            <ArrowHead {...head} />
            {edge.label && (
              <text className="picture-weight" x={at.x} y={at.y}>
                {edge.label.slice(0, 14)}
              </text>
            )}
          </g>
        );
      })}
      {boxes.map((_, i) => {
        const { x, y, h } = place[i];
        const [l, r] = [x - WIDE / 2, x + WIDE / 2];
        const asks = boxes[i].endsWith("?");
        return (
          <g key={i} className={`picture-node ${asks ? "asks" : ""}`}>
            {asks ? (
              <polygon points={`${l},${y + h / 2} ${l + 12},${y} ${r - 12},${y} ${r},${y + h / 2} ${r - 12},${y + h} ${l + 12},${y + h}`} />
            ) : (
              <rect x={l} y={y} width={WIDE} height={h} rx={8} />
            )}
            {texts[i].map((line, n) => (
              <text key={n} x={x} y={y + h / 2 + (n - (texts[i].length - 1) / 2) * LINE}>
                {line}
              </text>
            ))}
          </g>
        );
      })}
    </Svg>
  );
}
