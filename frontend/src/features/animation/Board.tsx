import { iconFor } from "./icons";
import type { Item } from "./scene";

/** Lines lie behind boxes, and boxes behind what points at them. */
const LAYERS = ["area", "line", "path", "box", "dot", "icon", "text", "frame", "pointer", "mover"];
const layerOf = (item: Item) =>
  LAYERS.indexOf(item.over ? "icon" : item.kind === "path" && item.area ? "area" : item.kind === "box" && item.tone === "frame" ? "frame" : item.kind);
const at = (x = 0, y = 0) => ({ transform: `translate(${x}px, ${y}px)` });

/** One or more lines of text around a middle. It is written anew when it changes, so everybody sees that. */
function Words({ text = "", x, y, size = 14 }: { text?: string; x: number; y: number; size?: number }) {
  const lines = text.split("\n");
  return (
    <text key={text} className="pop" textAnchor="middle" style={{ fontSize: size }}>
      {lines.map((line, i) => (
        <tspan key={i} x={x} y={y + size * 0.35 + (i - (lines.length - 1) / 2) * size * 1.2}>{line}</tspan>
      ))}
    </text>
  );
}

const LIFT = 7;
function Box({ item }: { item: Item }) {
  const { w = 0, h = 0 } = item;
  return (
    <>
      {item.deep && (
        <>
          <polygon className="top" points={`0,0 ${LIFT},${-LIFT} ${w + LIFT},${-LIFT} ${w},0`} />
          <polygon className="side" points={`${w},0 ${w + LIFT},${-LIFT} ${w + LIFT},${h - LIFT} ${w},${h}`} />
        </>
      )}
      <rect className="face" width={w} height={h} rx={item.round ?? (item.deep ? 1 : 3)} style={{ width: w, height: h }} />
      {item.text && (
        item.align === "left"
          ? <text x={9} y={h / 2 + (item.size ?? 14) * 0.35} className="left" style={{ fontSize: item.size ?? 14 }}>{item.text}</text>
          : <Words text={item.text} x={w / 2} y={item.foot ? h - 15 : h / 2} size={item.size} />
      )}
    </>
  );
}

function Line({ x = 0, y = 0, x2 = 0, y2 = 0, arrow }: Item) {
  const long = Math.hypot(x2 - x, y2 - y) || 1;
  const [ux, uy] = [(x2 - x) / long, (y2 - y) / long];
  const tip = [[x2, y2], [x2 - ux * 9 - uy * 4.5, y2 - uy * 9 + ux * 4.5], [x2 - ux * 9 + uy * 4.5, y2 - uy * 9 - ux * 4.5]];
  return (
    <>
      <line x1={x} y1={y} x2={arrow ? x2 - ux * 6 : x2} y2={arrow ? y2 - uy * 6 : y2} />
      {arrow && <polygon className="tip" points={tip.map((p) => p.join(",")).join(" ")} />}
    </>
  );
}

function LineLabel({ item }: { item: Item }) {
  const { x = 0, y = 0, x2 = 0, y2 = 0, text = "" } = item;
  const wide = text.length * 7.6 + 8;
  return (
    <g className={`line-label tone-${item.tone || "plain"}`} style={at((x + x2) / 2, (y + y2) / 2)}>
      <rect x={-wide / 2} y={-10} width={wide} height={20} rx={4} />
      <Words text={text} x={0} y={0} size={13} />
    </g>
  );
}

function Mover({ item, still }: { item: Item; still?: boolean }) {
  const { points = [[0, 0]], seconds = 1.6, picture, text } = item;
  const Icon = picture ? iconFor(picture) : null;
  const end = points[points.length - 1];
  const time = { dur: `${seconds}s`, repeatCount: "indefinite", calcMode: "linear" } as const;
  return (
    <>
      {item.anchor && (
        <line x1={item.anchor[0]} y1={item.anchor[1]} x2={end[0]} y2={end[1]}>
          {!still && [0, 1].map((k) => <animate key={k} attributeName={k ? "y2" : "x2"} values={points.map((p) => p[k]).join(";")} {...time} />)}
        </line>
      )}
      <g className="mover-dot" transform={still ? `translate(${end.join(" ")})` : undefined}>
        {Icon ? <Icon x={-14} y={-14} width={28} height={28} strokeWidth={1.8} /> : <circle r={8} />}
        {text && <text y={-14} textAnchor="middle">{text}</text>}
        {!still && <animateMotion values={points.map((p) => p.join(",")).join(";")} {...time} />}
      </g>
    </>
  );
}

function Drawn({ item, still }: { item: Item; still?: boolean }) {
  switch (item.kind) {
    case "box":
      return <Box item={item} />;
    case "dot":
      return (
        <>
          <circle className="face" r={item.r} />
          {item.text && <Words text={item.text} x={0} y={0} size={item.text.length > 3 ? 12 : 14} />}
        </>
      );
    case "line":
      return <Line {...item} />;
    case "path": {
      const line = `M${(item.points ?? []).map((p) => p.join(" ")).join("L")}`;
      return <path className={item.area ? "face" : "curve"} d={item.area ? `${line}Z` : line} />;
    }
    case "icon": {
      const Icon = iconFor(item.picture ?? "box");
      const size = item.size ?? 48;
      return <Icon x={-size / 2} y={-size / 2} width={size} height={size} strokeWidth={size > 60 ? 1.1 : 1.5} />;
    }
    case "text":
      return (
        <text key={item.text} className="pop" textAnchor={item.align === "left" ? "start" : item.align === "right" ? "end" : "middle"} style={{ fontSize: item.size ?? 14 }}>
          {item.text}
        </text>
      );
    case "pointer":
      return (
        <>
          <polygon className="tip" points={item.up ? "0,0 -6,9 6,9" : "0,0 -6,-9 6,-9"} />
          <text y={item.up ? 23 : -14} textAnchor="middle">{item.text}</text>
        </>
      );
    case "mover":
      return <Mover item={item} still={still} />;
  }
}

/** The drawing board after a step. A thing that changed its place moves there, because it keeps its name. */
export function Board({ items, height, label, step, still }: { items: Map<string, Item>; height: number; label: string; step: number; still?: boolean }) {
  const all = [...items].map(([name, item]) => ({ name, item, layer: layerOf(item) })).sort((a, b) => a.layer - b.layer);
  const fixed = (item: Item) => ["line", "path", "mover"].includes(item.kind);
  return (
    <svg className={still ? "stage board still" : "stage board"} viewBox={`0 0 760 ${height}`} role="img" aria-label={label}>
      {all.map(({ name, item }) => {
        const look = `${item.kind} tone-${item.tone || "plain"}${item.dash ? " dash" : ""}${item.bold ? " bold" : ""}`;
        return (
          // What travels starts again with every step
          <g key={item.kind === "mover" ? `${name}${step}` : name} className={look} style={fixed(item) ? undefined : at(item.x, item.y)}>
            <g className="appear"><Drawn item={item} still={still} /></g>
          </g>
        );
      })}
      {all.map(({ name, item }) => item.kind === "line" && item.text && <LineLabel key={`${name}:`} item={item} />)}
    </svg>
  );
}
