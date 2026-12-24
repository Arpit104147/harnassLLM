import type { ReactNode } from "react";

/** A drawing that shrinks with the chat column, and scrolls when it would get too small to read. */
export function Svg({ width, height, label, children }: { width: number; height: number; label: string; children: ReactNode }) {
  return (
    <div className="picture-scroll">
      <svg
        role="img"
        aria-label={label}
        viewBox={`0 0 ${width} ${height}`}
        style={{ maxWidth: width, minWidth: Math.min(width * 0.65, 560) }}
      >
        {children}
      </svg>
    </div>
  );
}

/** The point of a line, drawn as its own shape: markers need ids, which would collide. */
export function ArrowHead({ x, y, dx, dy, on }: { x: number; y: number; dx: number; dy: number; on?: boolean }) {
  const length = Math.hypot(dx, dy) || 1;
  const [ux, uy] = [dx / length, dy / length];
  const points = [
    [x, y],
    [x - ux * 8 - uy * 4, y - uy * 8 + ux * 4],
    [x - ux * 8 + uy * 4, y - uy * 8 - ux * 4],
  ];
  return <polygon className={on ? "picture-head on" : "picture-head"} points={points.join(" ")} />;
}
