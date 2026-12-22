import { readDiff } from "../../utils/describe";

/** The changed lines of a file, with their line numbers. */
export function DiffView({ diff }: { diff: string }) {
  return (
    <div className="diff" role="figure" aria-label="Changes">
      {readDiff(diff).rows.map((row, idx) => (
        <div key={idx} className={`diff-row ${row.kind}`}>
          <span className="diff-no">{row.line ?? "⋯"}</span>
          <span className="diff-sign">{row.kind === "add" ? "+" : row.kind === "del" ? "−" : " "}</span>
          <span className="diff-text">{row.text}</span>
        </div>
      ))}
    </div>
  );
}
