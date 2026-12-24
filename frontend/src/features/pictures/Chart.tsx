import { short, ticks } from "./scale";
import { Svg } from "./Svg";

const [H, LEFT, TOP] = [240, 48, 22];

export function Chart({ type, title, bars }: { type: "bar" | "line"; title: string; bars: { label: string; value: number }[] }) {
  const column = Math.max(34, Math.min(90, 380 / bars.length));
  const width = Math.max(300, LEFT + column * bars.length + 10);
  const tilted = bars.some((b) => b.label.length * 7 > column);
  const bottom = tilted ? 62 : 28;
  const low = Math.min(0, ...bars.map((b) => b.value));
  const high = Math.max(0, ...bars.map((b) => b.value)) || (low ? 0 : 1);
  const py = (v: number) => TOP + ((high - v) / (high - low)) * (H - TOP - bottom);
  const px = (i: number) => LEFT + column * (i + 0.5);
  const label = `${title || "Chart"}. ${bars.map((b) => `${b.label}: ${b.value}`).join(", ")}`;
  return (
    <>
      {title && <div className="picture-title">{title}</div>}
      <Svg width={width} height={H} label={label}>
        {ticks(low, high, 4).map((v) => (
          <g key={v}>
            <line className={v === 0 ? "picture-axis" : "picture-grid"} x1={LEFT} y1={py(v)} x2={width - 10} y2={py(v)} />
            <text className="picture-note end" x={LEFT - 6} y={py(v)}>
              {short(v)}
            </text>
          </g>
        ))}
        {type === "line" && <polyline className="picture-curve" points={bars.map((b, i) => `${px(i)},${py(b.value)}`).join(" ")} />}
        {bars.map((bar, i) => (
          <g key={i} className="picture-bar now">
            {type === "bar" ? (
              <rect x={px(i) - column * 0.35} y={Math.min(py(bar.value), py(0))} width={column * 0.7} height={Math.abs(py(bar.value) - py(0))} rx={3} />
            ) : (
              <circle cx={px(i)} cy={py(bar.value)} r={4} />
            )}
            <text x={px(i)} y={bar.value < 0 ? py(bar.value) + 11 : py(bar.value) - 10}>
              {short(bar.value)}
            </text>
            <text
              className={`picture-note ${tilted ? "end" : ""}`}
              transform={`translate(${px(i)} ${H - bottom + 14})${tilted ? " rotate(-40)" : ""}`}
            >
              {bar.label.length > 12 ? `${bar.label.slice(0, 11)}…` : bar.label}
            </text>
          </g>
        ))}
      </Svg>
    </>
  );
}
