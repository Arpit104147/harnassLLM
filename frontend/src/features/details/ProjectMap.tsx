const HUB_LINE_RE = /^\d+\.\s+`([^`]+)`\s*\(([^)]+)\)/;
const CENTER = { x: 180, y: 96 };

/** The most connected parts of the project, drawn around its centre. */
export function ProjectMap({ overview }: { overview: string }) {
  const hubs = overview
    .split(/\r?\n/)
    .map((line) => line.match(HUB_LINE_RE))
    .filter((m) => m !== null)
    .slice(0, 6)
    .map((m, idx, all) => {
      const angle = (idx / all.length) * Math.PI * 2 - Math.PI / 2;
      return {
        label: m[1],
        meta: m[2],
        x: CENTER.x + Math.cos(angle) * 106,
        y: CENTER.y + Math.sin(angle) * 64,
      };
    });
  if (hubs.length === 0) return null;
  return (
    <svg className="project-map" viewBox="0 0 360 192" role="img" aria-label="Most connected parts">
      {hubs.map((hub) => (
        <line key={hub.label} x1={CENTER.x} y1={CENTER.y} x2={hub.x} y2={hub.y} />
      ))}
      <circle cx={CENTER.x} cy={CENTER.y} r={7} />
      {hubs.map((hub) => (
        <g key={hub.label}>
          <title>{`${hub.label} (${hub.meta})`}</title>
          <rect x={hub.x - 54} y={hub.y - 12} width={108} height={24} rx={6} />
          <text x={hub.x} y={hub.y + 4} textAnchor="middle">
            {hub.label.length > 16 ? `${hub.label.slice(0, 15)}…` : hub.label}
          </text>
        </g>
      ))}
    </svg>
  );
}
