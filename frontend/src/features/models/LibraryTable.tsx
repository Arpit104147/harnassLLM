import { useState } from "react";
import { ArrowDown, ArrowUp, Ellipsis, Settings } from "lucide-react";
import type { EngineStatus, LibraryItem } from "../../api/client";
import { Abilities, formatBytes } from "./parts";
import { type RowAction, RowMenu } from "../../components/RowMenu";

type Column = "name" | "architecture" | "parameters" | "publisher" | "quantization" | "size_bytes" | "modified_at";

const COLUMNS: [Column, string][] = [
  ["name", "Model"],
  ["architecture", "Architecture"],
  ["parameters", "Parameters"],
  ["publisher", "Publisher"],
  ["quantization", "Compression"],
  ["modified_at", "Changed"],
  ["size_bytes", "Size"],
];

const TAGS: Partial<Record<EngineStatus["state"], string>> = {
  loading: "Loading",
  ready: "Loaded",
  sleeping: "Asleep",
};

/** How much of the free memory a model would take. It also needs some for the text, so "just fits" is tight. */
function Fit({ size, free }: { size: number; free: number }) {
  const share = size / free;
  const [level, words] = share > 1 ? ["no", "More than the memory that is free right now"] : share > 0.85 ? ["tight", "Just fits into the free memory"] : ["yes", "Fits into the free memory"];
  return (
    <span className={`fit ${level}`} role="img" aria-label={words} title={`${words} (${formatBytes(free)})`}>
      <span style={{ width: `${Math.min(100, share * 100).toFixed(0)}%` }} />
    </span>
  );
}

export function LibraryTable({
  models,
  selectedId,
  status,
  free = 0,
  onSelect,
  onSettings,
  actions,
}: {
  models: LibraryItem[];
  selectedId: string | null;
  /** Tells which model is loaded, or on its way */
  status: EngineStatus | null;
  /** Memory that is free right now, in bytes. Zero when it is not known */
  free?: number;
  onSelect: (id: string) => void;
  /** Opens the side panel with the load settings */
  onSettings: (id: string) => void;
  /** What the "…" of a row offers */
  actions: (model: LibraryItem) => RowAction[];
}) {
  const [sort, setSort] = useState<{ by: Column; down: boolean }>({ by: "name", down: false });
  const sorted = [...models].sort((a, b) => {
    const [x, y] = [a[sort.by], b[sort.by]];
    const order =
      typeof x === "number" && typeof y === "number"
        ? x - y
        : String(x).localeCompare(String(y), undefined, { numeric: true });
    return sort.down ? -order : order;
  });
  return (
    <div className="library-scroll">
      <table className="library">
        <thead>
          <tr>
            {COLUMNS.map(([key, label]) => (
              <th
                key={key}
                className={`col-${key}`}
                aria-sort={sort.by !== key ? undefined : sort.down ? "descending" : "ascending"}
              >
                <button
                  type="button"
                  onClick={() => setSort({ by: key, down: sort.by === key && !sort.down })}
                >
                  {label}
                  {sort.by === key && (sort.down ? <ArrowDown size={12} /> : <ArrowUp size={12} />)}
                </button>
              </th>
            ))}
            <th className="col-actions">
              <span>Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((m) => (
            <tr
              key={m.id}
              aria-selected={m.id === selectedId}
              className={m.problem ? "broken" : undefined}
              onClick={() => onSelect(m.id)}
            >
              <td className="col-name">
                <div>
                  <button type="button" className="library-name" title={m.problem || m.id}>
                    {m.name}
                  </button>
                  <Abilities model={m} />
                  {m.id === status?.model_id && TAGS[status.state] && (
                    <span className={`tag ${status.state === "ready" ? "ok" : ""}`}>{TAGS[status.state]}</span>
                  )}
                </div>
              </td>
              <td className="col-architecture">
                <span className="tag">{m.architecture || "unknown"}</span>
              </td>
              <td className="col-parameters">{m.parameters}</td>
              <td className="col-publisher">{m.publisher}</td>
              <td className="col-quantization">{m.quantization}</td>
              <td className="col-modified_at">{new Date(m.modified_at).toLocaleDateString()}</td>
              <td className="col-size_bytes">
                {formatBytes(m.size_bytes)}
                {free > 0 && <Fit size={m.size_bytes} free={free} />}
              </td>
              <td className="col-actions" onClick={(e) => e.stopPropagation()}>
                <div>
                  <RowMenu label={`More for ${m.name}`} icon={<Ellipsis size={15} />} actions={actions(m)} />
                  {m.kind === "chat" && !m.problem ? (
                    <button
                      type="button"
                      className="row-button"
                      aria-label={`Load settings of ${m.name}`}
                      title="Load settings"
                      onClick={() => onSettings(m.id)}
                    >
                      <Settings size={15} />
                      {m.changed && (
                        <span className="changed-dot" role="img" aria-label="Has its own settings" />
                      )}
                    </button>
                  ) : (
                    <span className="row-button" />
                  )}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
