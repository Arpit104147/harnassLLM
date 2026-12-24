import { useMemo, useState } from "react";
import type { Formula } from "./formula";
import type { Slider } from "./read";
import { short, ticks } from "./scale";
import { Svg } from "./Svg";

const [W, H, LEFT, TOP] = [440, 280, 44, 10];
const SAMPLES = 320;

const first = ({ from, to }: Slider) => (from <= 1 && to >= 1 ? 1 : (from + to) / 2);

function sample(run: Formula, [from, to]: [number, number], values: Record<string, number>): [number, number][] {
  return Array.from({ length: SAMPLES + 1 }, (_, i) => {
    const x = from + ((to - from) * i) / SAMPLES;
    return [x, run({ ...values, x })];
  });
}

/** The heights to show: fixed while the sliders move, and not stretched by a pole. */
export function heights(run: Formula, x: [number, number], sliders: Slider[]): [number, number] {
  const start = Object.fromEntries(sliders.map((s) => [s.name, first(s)]));
  const tried = [start, ...sliders.flatMap((s) => [{ ...start, [s.name]: s.from }, { ...start, [s.name]: s.to }])];
  const found = tried
    .flatMap((values) => sample(run, x, values).map((p) => p[1]))
    .filter(Number.isFinite)
    .sort((a, b) => a - b);
  if (!found.length) return [-10, 10];
  let [low, high] = [found[0], found[found.length - 1]];
  const at = (part: number) => found[Math.floor(part * (found.length - 1))];
  const usual = at(0.95) - at(0.05);
  if (usual > 0 && high - low > usual * 8) [low, high] = [at(0.05) - usual / 2, at(0.95) + usual / 2];
  if (high - low < 1e-9) return [low - 1, high + 1];
  const room = (high - low) * 0.06;
  return [low - room, high + room];
}

export function FunctionPlot({ text, run, x, sliders }: { text: string; run: Formula; x: [number, number]; sliders: Slider[] }) {
  const [values, setValues] = useState(() => Object.fromEntries(sliders.map((s) => [s.name, first(s)])));
  const [low, high] = useMemo(() => heights(run, x, sliders), [run, x, sliders]);
  const px = (v: number) => LEFT + ((v - x[0]) / (x[1] - x[0])) * (W - LEFT - 10);
  const py = (v: number) => TOP + ((high - v) / (high - low)) * (H - TOP - 24);

  // The line breaks where there is no value, or where it jumps from one edge to the other
  const lines: string[][] = [[]];
  let before: number | null = null;
  for (const [at, y] of sample(run, x, values)) {
    if (!Number.isFinite(y) || (before !== null && Math.abs(y - before) > (high - low) * 0.9)) lines.push([]);
    before = Number.isFinite(y) ? y : null;
    if (before === null) continue;
    const kept = Math.min(high + (high - low), Math.max(low - (high - low), y));
    lines[lines.length - 1].push(`${px(at).toFixed(1)},${py(kept).toFixed(1)}`);
  }

  const settings = sliders.map((s) => `${s.name} = ${short(values[s.name])}`).join(", ");
  return (
    <>
      <Svg width={W} height={H} label={`Graph of y = ${text}${settings ? ` with ${settings}` : ""}, x from ${x[0]} to ${x[1]}`}>
        {ticks(low, high).map((v) => (
          <g key={`y${v}`}>
            <line className={v === 0 ? "picture-axis" : "picture-grid"} x1={LEFT} y1={py(v)} x2={W - 10} y2={py(v)} />
            <text className="picture-note end" x={LEFT - 5} y={py(v)}>
              {short(v)}
            </text>
          </g>
        ))}
        {ticks(x[0], x[1], 8).map((v) => (
          <g key={`x${v}`}>
            <line className={v === 0 ? "picture-axis" : "picture-grid"} x1={px(v)} y1={TOP} x2={px(v)} y2={H - 24} />
            <text className="picture-note" x={px(v)} y={H - 12}>
              {short(v)}
            </text>
          </g>
        ))}
        <svg x={LEFT} y={TOP} width={W - LEFT - 10} height={H - TOP - 24} viewBox={`${LEFT} ${TOP} ${W - LEFT - 10} ${H - TOP - 24}`}>
          {lines.map((points, i) => (
            <polyline key={i} className="picture-curve" points={points.join(" ")} />
          ))}
        </svg>
      </Svg>
      <div className="picture-say">y = {text}</div>
      {sliders.map((slider) => (
        <label key={slider.name} className="picture-slider">
          <span>
            {slider.name} = {short(values[slider.name])}
          </span>
          <input
            type="range"
            aria-label={slider.name}
            min={slider.from}
            max={slider.to}
            step={(slider.to - slider.from) / 100}
            value={values[slider.name]}
            onChange={(e) => setValues({ ...values, [slider.name]: Number(e.target.value) })}
          />
        </label>
      ))}
    </>
  );
}
