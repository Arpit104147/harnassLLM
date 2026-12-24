import { Svg } from "./Svg";
import { Player } from "./Player";
import { type SortMethod, sortSteps } from "./steps/sort";

const COLUMN = 44;
const TALL = 120;

export function Sort({ values, by }: { values: number[]; by?: SortMethod }) {
  const steps = by ? sortSteps(values, by) : [{ values, mark: [], done: [], say: "" }];
  const low = Math.min(0, ...values);
  const span = Math.max(0, ...values) - low || 1;
  const zero = 20 + TALL * (1 + low / span);
  return (
    <Player
      steps={steps}
      draw={(step) => (
        <Svg
          width={values.length * COLUMN + 8}
          height={TALL + 40}
          label={`${by ? `${by} sort, ` : ""}numbers: ${step.values.join(", ")}`}
        >
          {step.values.map((value, i) => {
            const state = step.mark.includes(i) ? "now" : step.done.includes(i) ? "done" : "";
            const tall = (Math.abs(value) / span) * TALL;
            const top = value < 0 ? zero : zero - tall;
            const x = i * COLUMN + 8;
            return (
              <g key={i} className={`picture-bar ${state}`}>
                <rect x={x} y={top} width={COLUMN - 8} height={Math.max(2, tall)} rx={3} />
                <text x={x + (COLUMN - 8) / 2} y={value < 0 ? top + tall + 12 : top - 9}>
                  {value}
                </text>
              </g>
            );
          })}
        </Svg>
      )}
    />
  );
}
