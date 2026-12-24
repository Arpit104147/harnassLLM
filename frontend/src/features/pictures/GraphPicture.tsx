import { Player } from "./Player";
import { ArrowHead, Svg } from "./Svg";
import { type Graph, type Search, graphSteps } from "./steps/graph";

const R = 17;

export function GraphPicture({ graph, start, end, show }: { graph: Graph; start: string; end?: string; show?: Search }) {
  const steps = show
    ? graphSteps(graph, show, start, end)
    : [{ at: null, visited: [], used: [], far: {} as Record<string, number>, say: "" }];
  const size = Math.max(70, graph.nodes.length * 13);
  const width = Math.max(340, size * 2 + 80);
  const height = size * 2 + 80;
  // On a circle, the first one on the left
  const place = new Map(
    graph.nodes.map((name, i) => {
      const angle = Math.PI + (i * 2 * Math.PI) / graph.nodes.length;
      return [name, { x: width / 2 + size * Math.cos(angle), y: height / 2 + size * Math.sin(angle) }];
    }),
  );
  const links = graph.edges.map((e) => `${e.from} to ${e.to}${e.weight === undefined ? "" : ` (${e.weight})`}`);
  return (
    <Player
      steps={steps}
      draw={(step) => (
        <Svg width={width} height={height} label={`Graph with ${links.join(", ")}`}>
          {graph.edges.map((edge, i) => {
            const a = place.get(edge.from)!;
            const b = place.get(edge.to)!;
            const on = step.used.includes(i);
            const [dx, dy] = [b.x - a.x, b.y - a.y];
            const length = Math.hypot(dx, dy) || 1;
            const tip = { x: b.x - (dx / length) * R, y: b.y - (dy / length) * R };
            // Two edges there and back would hide each other
            const back = graph.directed && graph.edges.some((o) => o.from === edge.to && o.to === edge.from);
            const side = back ? 5 : 0;
            const [ox, oy] = [(-dy / length) * side, (dx / length) * side];
            return (
              <g key={i}>
                <line className={`picture-line ${on ? "on" : ""}`} x1={a.x + ox} y1={a.y + oy} x2={tip.x + ox} y2={tip.y + oy} />
                {graph.directed && <ArrowHead x={tip.x + ox} y={tip.y + oy} dx={dx} dy={dy} on={on} />}
                {edge.weight !== undefined && (
                  // Not in the middle, where the lines across the circle meet
                  <text className="picture-weight" x={a.x + dx * 0.38 + ox * 2} y={a.y + dy * 0.38 + oy * 2}>
                    {edge.weight}
                  </text>
                )}
              </g>
            );
          })}
          {graph.nodes.map((name) => {
            const { x, y } = place.get(name)!;
            const state = name === step.at ? "now" : step.visited.includes(name) ? "seen" : "";
            const out = { x: x + ((x - width / 2) / size) * 29, y: y + ((y - height / 2) / size) * 29 };
            return (
              <g key={name} className={`picture-node ${state}`}>
                <circle cx={x} cy={y} r={R} />
                <text x={x} y={y}>
                  {name}
                </text>
                {step.far[name] !== undefined && (
                  <text className="picture-note" x={out.x} y={out.y}>
                    {step.far[name]}
                  </text>
                )}
              </g>
            );
          })}
        </Svg>
      )}
    />
  );
}
