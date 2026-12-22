import { useState } from "react";
import { ArrowDown, ArrowUp } from "lucide-react";
import type { EngineStatus, LibraryItem } from "../../api/client";
import { Abilities, formatBytes } from "./parts";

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

export function LibraryTable({
  models,
  selectedId,
  status,
  onSelect,
}: {
  models: LibraryItem[];
  selectedId: string | null;
  /** Tells which model is loaded, or on its way */
  status: EngineStatus | null;
  onSelect: (id: string) => void;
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
                  {m.changed && (
                    <span
                      className="changed-dot"
                      role="img"
                      aria-label="Has its own settings"
                      title="Has its own settings"
                    />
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
              <td className="col-size_bytes">{formatBytes(m.size_bytes)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
