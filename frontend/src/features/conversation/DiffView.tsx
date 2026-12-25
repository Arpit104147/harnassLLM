import { useState } from "react";
import { readDiff } from "../../utils/describe";

type DiffRow = ReturnType<typeof readDiff>["rows"][number];

interface SplitPair {
  left: DiffRow | null;
  right: DiffRow | null;
}

function toSplitPairs(rows: DiffRow[]): SplitPair[] {
  const pairs: SplitPair[] = [];
  let i = 0;
  while (i < rows.length) {
    const row = rows[i];
    if (row.kind === "del") {
      const dels: DiffRow[] = [];
      const adds: DiffRow[] = [];
      while (i < rows.length && rows[i].kind === "del") dels.push(rows[i++]);
      while (i < rows.length && rows[i].kind === "add") adds.push(rows[i++]);
      const count = Math.max(dels.length, adds.length);
      for (let j = 0; j < count; j++) {
        pairs.push({ left: dels[j] ?? null, right: adds[j] ?? null });
      }
    } else if (row.kind === "add") {
      pairs.push({ left: null, right: row });
      i++;
    } else {
      pairs.push({ left: row, right: row });
      i++;
    }
  }
  return pairs;
}

/** The changed lines of a file, with Unified or side-by-side Split view. */
export function DiffView({ diff }: { diff: string }) {
  const [split, setSplit] = useState(false);
  const { rows } = readDiff(diff);
  const hasChange = rows.some((r) => r.kind === "add" || r.kind === "del");
  const showSplit = split && hasChange;

  return (
    <div className="diff-wrap">
      {hasChange && (
        <div className="diff-mode-toggle" role="group" aria-label="Diff view mode">
          <button type="button" className="btn small plain" aria-pressed={!split} onClick={() => setSplit(false)}>
            Unified
          </button>
          <button type="button" className="btn small plain" aria-pressed={split} onClick={() => setSplit(true)}>
            Split
          </button>
        </div>
      )}
      <div className={`diff ${showSplit ? "diff-split" : ""}`} role="figure" aria-label="Changes">
        {showSplit
          ? toSplitPairs(rows).map((pair, idx) => (
              <div key={idx} className="diff-split-row">
                <div className={`diff-row ${pair.left?.kind ?? "empty"}`}>
                  <span className="diff-no">{pair.left?.line ?? ""}</span>
                  <span className="diff-sign">{pair.left?.kind === "del" ? "−" : " "}</span>
                  <span className="diff-text">{pair.left?.text ?? ""}</span>
                </div>
                <div className={`diff-row ${pair.right?.kind ?? "empty"}`}>
                  <span className="diff-no">{pair.right?.line ?? ""}</span>
                  <span className="diff-sign">{pair.right?.kind === "add" ? "+" : " "}</span>
                  <span className="diff-text">{pair.right?.text ?? ""}</span>
                </div>
              </div>
            ))
          : rows.map((row, idx) => (
              <div key={idx} className={`diff-row ${row.kind}`}>
                <span className="diff-no">{row.line ?? "⋯"}</span>
                <span className="diff-sign">{row.kind === "add" ? "+" : row.kind === "del" ? "−" : " "}</span>
                <span className="diff-text">{row.text}</span>
              </div>
            ))}
      </div>
    </div>
  );
}
