import { useState } from "react";
import type { MapView } from "../../api/client";
import { BOX, WIDTH, layout } from "./mapLayout";

const FEW = 8;
const cut = (name: string, most: number) => (name.length > most ? `${name.slice(0, most - 1)}…` : name);
const times = (n: number) => (n === 1 ? "once" : `${n} times`);

/** A web page has no functions of its own that count. It only loads the others. */
const size = (name: string, parts: number) =>
  /\.html?$/.test(name) ? "page" : parts === 0 ? "no parts" : parts === 1 ? "1 part" : `${parts} parts`;

/** The files of the project with arrows to those they use, and below it the parts that are used most. */
export function ProjectMap({ view, onOpenFile }: { view: MapView; onOpenFile?: (path: string) => void }) {
  const [chosen, setChosen] = useState<string | null>(null);
  const { files = [], links = [], parts = [], more_files = 0 } = view;
  if (files.length === 0) return null;
  const { boxes, arrows, height } = layout(view);
  const picked = boxes.find((b) => b.path === chosen);
  const mine = (link: { source: string; target: string }) => link.source === chosen || link.target === chosen;
  const nameOf = (path: string) => boxes.find((b) => b.path === path)?.name ?? path;
  const list = (from: "source" | "target", to: "source" | "target") =>
    links.filter((l) => l[from] === chosen).map((l) => `${nameOf(l[to])} (${times(l.times)})`).join(", ");
  const shown = parts.filter((p) => (picked ? p.file === picked.path : p.used > 0)).slice(0, FEW);
  const most = Math.max(1, ...shown.map((p) => p.used));
  return (
    <>
      <div className="project-map">
        <svg viewBox={`0 0 ${WIDTH} ${height}`} role="group" aria-label="Files and what they use">
          <defs>
            <marker id="map-tip" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M0 0 L8 4 L0 8 z" />
            </marker>
            <marker id="map-tip-on" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto">
              <path className="on" d="M0 0 L8 4 L0 8 z" />
            </marker>
          </defs>
          {arrows.map((a) => (
            <path
              key={`${a.source} ${a.target}`}
              className={`arrow ${picked ? (mine(a) ? "on" : "off") : ""}`}
              d={a.path}
              strokeWidth={Math.min(3, 1 + a.times / 4)}
              markerEnd={`url(#map-tip${picked && mine(a) ? "-on" : ""})`}
            >
              <title>{`${nameOf(a.source)} uses ${nameOf(a.target)} ${times(a.times)}`}</title>
            </path>
          ))}
          {boxes.map((b) => {
            const near = !picked || b === picked || links.some((l) => mine(l) && (l.source === b.path || l.target === b.path));
            const choose = () => setChosen(b === picked ? null : b.path);
            return (
              <g
                key={b.path}
                className={`file ${b === picked ? "on" : near ? "" : "off"}`}
                role="button"
                tabIndex={0}
                aria-pressed={b === picked}
                aria-label={`${b.name}, ${size(b.name, b.parts)}`}
                onClick={choose}
                onKeyDown={(e) => {
                  if (e.key !== "Enter" && e.key !== " ") return;
                  e.preventDefault();
                  choose();
                }}
              >
                <title>{b.path}</title>
                <rect x={b.x} y={b.y} width={BOX.width} height={BOX.height} rx={8} />
                <text x={b.x + BOX.width / 2} y={b.y + 18} textAnchor="middle">
                  {cut(b.name, 15)}
                </text>
                <text className="count" x={b.x + BOX.width / 2} y={b.y + 33} textAnchor="middle">
                  {size(b.name, b.parts)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
      {more_files > 0 && (
        <p className="hint">{`The ${files.length} files with the most links. ${more_files.toLocaleString("en")} more are not drawn.`}</p>
      )}
      {picked ? (
        <div className="map-words">
          <div className="field-row">
            <strong title={picked.path}>{picked.name}</strong>
            <span className="grow" />
            {onOpenFile && (
              <button type="button" className="btn small" onClick={() => onOpenFile(picked.path)}>
                Open file
              </button>
            )}
            <button type="button" className="btn small plain" onClick={() => setChosen(null)}>
              Show all
            </button>
          </div>
          <p className="hint">
            {list("source", "target") ? `Uses ${list("source", "target")}. ` : "Uses no other file. "}
            {list("target", "source") ? `Is used by ${list("target", "source")}.` : "No other file uses it."}
          </p>
        </div>
      ) : (
        <strong>Most used parts</strong>
      )}
      {shown.length > 0 ? (
        <ul className="map-parts" aria-label={picked ? `Parts of ${picked.name}` : "Most used parts"}>
          {shown.map((p) => (
            <li key={`${p.file} ${p.name} ${p.line}`} title={`${p.file}${p.line ? `, line ${p.line}` : ""}`}>
              <code>{p.name}</code>
              <span className="muted">{picked ? (p.line ? `line ${p.line}` : "") : nameOf(p.file)}</span>
              <span className="bar" aria-hidden="true">
                <i style={{ width: `${(p.used / most) * 100}%` }} />
              </span>
              <span className="used">{p.used === 0 ? "not used" : `used ${times(p.used)}`}</span>
            </li>
          ))}
        </ul>
      ) : (
        picked?.parts !== 0 && <p className="hint">No part is used by another one yet.</p>
      )}
    </>
  );
}
