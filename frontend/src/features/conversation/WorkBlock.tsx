import { type ReactNode, memo, useState } from "react";
import {
  Blocks,
  Brain,
  ChevronDown,
  ChevronRight,
  FilePen,
  FileText,
  Globe,
  History,
  Map as MapIcon,
  RotateCcw,
  Search,
  SquareTerminal,
} from "lucide-react";
import type { ToolItem, TurnPart } from "../../state/timeline";
import { describeTool, describeTools, editOf, formatSeconds, toolName } from "../../utils/describe";
import { DiffView } from "./DiffView";

export type WorkPart = Extract<TurnPart, { kind: "thinking" | "tools" }>;

const ICONS: Record<string, typeof Search> = {
  read: FileText,
  edit: FilePen,
  search: Search,
  run: SquareTerminal,
  map: MapIcon,
  recall: History,
  web: Globe,
};

function Fold({ head, children }: { head: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="fold">
      <button
        type="button"
        className="fold-head"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        {head}
      </button>
      {open && <div className="fold-body">{children}</div>}
    </div>
  );
}

/** What the app found wrong in the file it saved, without the sentence that is for the model. */
function mistakeIn(output = ""): string {
  const found = output.match(/^The file is saved, but (.+?)(?: Repair it now\.)?$/m)?.[1];
  return found ? found[0].toUpperCase() + found.slice(1) : "";
}

function ToolRow({ item, onUndo }: { item: ToolItem; onUndo: (stepId: number) => void }) {
  const Icon = ICONS[toolName(item)] ?? Blocks;
  const { result } = item;
  const { diff, step } = editOf(item);
  const mistake = mistakeIn(result?.output);
  return (
    <div className="tool-row">
      <Fold
        head={
          <>
            <Icon size={14} />
            <span className="tool-label">{describeTool(item)}</span>
            {result && !result.ok && <span className="tag err">failed</span>}
            {mistake && <span className="tag warn">has a mistake</span>}
            {!result && <span className="tag">running</span>}
          </>
        }
      >
        {result?.error && <pre className="tool-output err">{result.error}</pre>}
        {mistake && <p className="tool-note">{mistake}</p>}
        {diff ? (
          <DiffView diff={diff} />
        ) : (
          result?.output && <pre className="tool-output">{result.output}</pre>
        )}
        {!result && <pre className="tool-output">{JSON.stringify(item.call.arguments, null, 2)}</pre>}
      </Fold>
      {step !== undefined && (
        <button
          type="button"
          className="ghost-btn"
          title="Put the file back to how it was before this edit"
          onClick={() => onUndo(step)}
        >
          <RotateCcw size={13} />
          Undo
        </button>
      )}
    </div>
  );
}

/** Thinking and tool steps between two pieces of text, folded into one line. */
export const WorkBlock = memo(function WorkBlock({
  parts,
  onUndo,
}: {
  parts: WorkPart[];
  onUndo: (stepId: number) => void;
}) {
  const items = parts.flatMap((p) => (p.kind === "tools" ? p.items : []));
  const seconds = parts.reduce((sum, p) => sum + (p.kind === "thinking" ? (p.seconds ?? 0) : 0), 0);
  const thought = parts.some((p) => p.kind === "thinking");
  const thoughtLabel = seconds >= 1 ? `Thought for ${formatSeconds(seconds)}` : "Thought";
  const failed = items.filter((i) => i.result && !i.result.ok).length;
  // Only what really happened: not steps that failed, still run or wait for approval
  const done = items.filter((i) => i.result?.ok);
  return (
    <Fold
      head={
        <>
          {items.length > 0 ? null : <Brain size={14} />}
          <span className="work-label">
            {done.length > 0
              ? describeTools(done)
              : items.length === 0
                ? thoughtLabel
                : items.length === 1
                  ? describeTool(items[0])
                  : `${items.length} steps`}
          </span>
          {items.length > 0 && thought && seconds >= 1 && (
            <span className="muted">{formatSeconds(seconds)}</span>
          )}
          {failed > 0 && <span className="tag err">{failed} failed</span>}
        </>
      }
    >
      {parts.map((part, idx) =>
        part.kind === "thinking" ? (
          <div key={idx} className="thinking-text">
            {part.text.trim()}
          </div>
        ) : (
          part.items.map((item) => <ToolRow key={item.call.id} item={item} onUndo={onUndo} />)
        ),
      )}
    </Fold>
  );
});
