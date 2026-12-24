import { Player } from "./Player";
import { ArrowHead, Svg } from "./Svg";
import { type SequenceAction, type SequenceKind, sequenceSteps } from "./steps/sequence";

const BOX = 64;

export function Sequence({ type, values, actions }: { type: SequenceKind; values: string[]; actions: SequenceAction[] }) {
  const steps = sequenceSteps(type, values, actions);
  const most = Math.max(1, ...steps.map((s) => s.items.length));
  const stacked = type === "stack";
  const gap = type === "list" ? 22 : 4;
  const width = stacked ? 240 : Math.max(280, most * (BOX + gap) + 24);
  const height = stacked ? most * 38 + 36 : 88;
  return (
    <Player
      steps={steps}
      draw={({ items, mark }) => (
        <Svg width={width} height={height} label={`${type}: ${items.join(", ") || "empty"}`}>
          {!items.length && (
            <text className="picture-note" x={width / 2} y={height / 2}>
              empty
            </text>
          )}
          {items.map((item, i) => {
            const x = stacked ? 70 : 12 + i * (BOX + gap);
            const y = stacked ? height - 12 - (i + 1) * 38 : 16;
            const w = stacked ? 100 : BOX;
            return (
              <g key={i} className={`picture-node ${i === mark ? "now" : ""}`}>
                <rect x={x} y={y} width={w} height={34} rx={4} />
                <text x={x + w / 2} y={y + 17}>
                  {item}
                </text>
                {type === "list" && i < items.length - 1 && (
                  <>
                    <line className="picture-line" x1={x + BOX} y1={y + 17} x2={x + BOX + gap - 2} y2={y + 17} />
                    <ArrowHead x={x + BOX + gap} y={y + 17} dx={1} dy={0} />
                  </>
                )}
              </g>
            );
          })}
          {stacked && items.length > 0 && (
            <text className="picture-note" x={200} y={height - 12 - items.length * 38 + 17}>
              top
            </text>
          )}
          {type === "queue" && items.length > 0 && (
            <>
              <text className="picture-note" x={12 + BOX / 2} y={68}>
                front
              </text>
              {items.length > 1 && (
                <text className="picture-note" x={12 + (items.length - 1) * (BOX + gap) + BOX / 2} y={68}>
                  back
                </text>
              )}
            </>
          )}
        </Svg>
      )}
    />
  );
}
