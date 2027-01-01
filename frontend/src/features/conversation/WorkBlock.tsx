import { type ReactNode, memo, useMemo, useState } from "react";
import {
  Blocks,
  Brain,
  Calculator,
  ChevronDown,
  ChevronRight,
  Compass,
  ExternalLink,
  FilePen,
  FileText,
  Globe,
  History,
  Map as MapIcon,
  RotateCcw,
  Search,
  Server,
  SquareTerminal,
} from "lucide-react";
import type { Attachment } from "../../api/client";
import type { ToolItem, TurnPart } from "../../state/timeline";
import { describeTool, describeTools, editOf, formatSeconds, toolName, toolTarget } from "../../utils/describe";
import { AttachmentList } from "../composer/AttachmentList";
import { DiffView } from "./DiffView";
import { Markdown } from "./Markdown";

export type WorkPart = Extract<TurnPart, { kind: "thinking" | "tools" }>;

const ICONS: Record<string, typeof Search> = {
  read: FileText,
  edit: FilePen,
  search: Search,
  run: SquareTerminal,
  map: MapIcon,
  explore: Compass,
  recall: History,
  web: Globe,
  analyze: Calculator,
  server_start: Server,
  server_logs: Server,
  server_stop: Server,
  inspect_page: Globe,
  browser: Globe,
};

const CHART_RE = /!\[([^\]\n]*)\]\(attachment:(\w+)\)/g;

/** The charts that Python drew from attached data. The app shows them, because a model can forget to. */
export function Charts({ parts, load }: { parts: WorkPart[]; load: (item: Attachment) => Promise<Blob> }) {
  const found = parts
    .flatMap((part) => (part.kind === "tools" ? part.items : []))
    .filter((item) => toolName(item) === "analyze" && item.result?.ok)
    .flatMap((item) => [...item.result!.output.matchAll(CHART_RE)].map(([, name, id]) => `${id} ${name}`))
    .join("\n");
  // The same list for the same charts, so that none is loaded again with every word of the answer
  const items = useMemo(
    () =>
      found
        .split("\n")
        .filter(Boolean)
        .map((line) => {
          const [id, ...name] = line.split(" ");
          return { id, name: name.join(" "), kind: "image" } as Attachment;
        }),
    [found],
  );
  return <AttachmentList items={items} load={load} large />;
}

function Fold({ head, className = "", children }: { head: ReactNode; className?: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`fold ${className}`}>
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

/** How many lines came and went */
function Lines({ added, removed }: { added: number; removed: number }) {
  if (added + removed === 0) return null;
  return (
    <span className="delta-chips" aria-hidden="true" title={`${added} added, ${removed} removed`}>
      {added > 0 && <span className="delta-add">+{added}</span>}
      {removed > 0 && <span className="delta-del">−{removed}</span>}
    </span>
  );
}

/** What the app found wrong in the file it saved, without the sentence that is for the model. */
function mistakeIn(output = ""): string {
  const found = output.match(/^The file is saved, but (.+?)(?: Repair it now\.)?$/m)?.[1];
  return found ? found[0].toUpperCase() + found.slice(1) : "";
}

/** Split `[Explore: 3 reads, 2 searches]\n...` into its pill label and body. */
function splitExploreOutput(output = ""): { summary: string; body: string } {
  const match = output.match(/^\[Explore:\s*([^\]]+)\]\n?([\s\S]*)$/);
  if (!match) return { summary: "", body: output };
  return { summary: match[1].trim(), body: match[2].trim() };
}

function ToolRow({
  item,
  onUndo,
  onOpenFile,
  load,
}: {
  item: ToolItem;
  onUndo: (stepId: number) => void;
  onOpenFile?: (path: string) => void;
  load?: (item: Attachment) => Promise<Blob>;
}) {
  const name = toolName(item);
  const Icon = ICONS[name] ?? Blocks;
  const { result } = item;
  const { diff, step, editCount, added, removed } = editOf(item);
  const mistake = mistakeIn(result?.output);
  const isExplore = name === "explore";
  const explore = isExplore && result?.ok ? splitExploreOutput(result.output) : null;
  const filePath = name === "edit" ? toolTarget(item) : "";
  return (
    <div className="tool-row">
      <Fold
        head={
          <>
            <Icon size={14} />
            <span className="tool-label">{describeTool(item)}</span>
            {name === "edit" && result?.ok && <Lines added={added} removed={removed} />}
            {editCount && editCount > 1 && <span className="tag">{editCount} edits</span>}
            {explore?.summary && <span className="tag">{explore.summary}</span>}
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
        ) : explore?.body ? (
          <div className="explore-body">
            <Markdown text={explore.body} />
          </div>
        ) : (
          result?.output && <pre className="tool-output">{result.output}</pre>
        )}
        {load && <AttachmentList items={result?.attachments ?? []} load={load} />}
        {name === "analyze" && result && (
          <pre className="tool-output">{String(item.call.arguments?.code ?? "").trim()}</pre>
        )}
        {!result && <pre className="tool-output">{JSON.stringify(item.call.arguments, null, 2)}</pre>}
      </Fold>
      {filePath && result?.ok && onOpenFile && (
        <button
          type="button"
          className="ghost-btn"
          title="Open file in the editor"
          onClick={() => onOpenFile(filePath)}
        >
          <ExternalLink size={13} />
          Open
        </button>
      )}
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
  onOpenFile,
  load,
}: {
  parts: WorkPart[];
  onUndo: (stepId: number) => void;
  onOpenFile?: (path: string) => void;
  /** Reads a picture that a step took. Without it, only its words show */
  load?: (item: Attachment) => Promise<Blob>;
}) {
  const items = parts.flatMap((p) => (p.kind === "tools" ? p.items : []));
  const seconds = parts.reduce((sum, p) => sum + (p.kind === "thinking" ? (p.seconds ?? 0) : 0), 0);
  const thought = parts.some((p) => p.kind === "thinking");
  const thoughtLabel = seconds >= 1 ? `Thought for ${formatSeconds(seconds)}` : "Thought";
  const failed = items.filter((i) => i.result && !i.result.ok).length;
  // Only what really happened: not steps that failed, still run or wait for approval
  const done = items.filter((i) => i.result?.ok);
  const edits = done.filter((i) => toolName(i) === "edit").map(editOf);
  return (
    <Fold
      className={items.length > 0 ? "work" : ""}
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
          <span className="grow" />
          <Lines
            added={edits.reduce((sum, e) => sum + e.added, 0)}
            removed={edits.reduce((sum, e) => sum + e.removed, 0)}
          />
        </>
      }
    >
      {parts.map((part, idx) =>
        part.kind === "thinking" ? (
          <div key={idx} className="thinking-text">
            {part.text.trim()}
          </div>
        ) : (
          part.items.map((item) => (
            <ToolRow key={item.call.id} item={item} onUndo={onUndo} onOpenFile={onOpenFile} load={load} />
          ))
        ),
      )}
    </Fold>
  );
});
