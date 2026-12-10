import { memo, useState } from "react";
import { ChevronDown, ChevronRight, RotateCcw, ShieldAlert } from "lucide-react";
import type {
  ApprovalScope,
  SnapshotEntry,
  ToolCallEventData,
  ToolResultEventData,
} from "../api/client";
import type { PermissionPrompt } from "../state/chatFsm";
import { classifyDiffLines } from "../utils/streamBlocks";

export interface TimelineToolItem {
  call: ToolCallEventData;
  result?: ToolResultEventData;
}

function summarizeToolRow(call: ToolCallEventData, result?: ToolResultEventData): string {
  const args = call.arguments || {};
  const target =
    (typeof args.path === "string" && args.path) ||
    (typeof args.command === "string" && args.command) ||
    (typeof args.target === "string" && args.target) ||
    (typeof args.pattern === "string" && args.pattern) ||
    (typeof args.mode === "string" && args.mode) ||
    "";
  const prefix =
    call.name === "fs_read"
      ? "Read"
      : call.name === "fs_edit"
        ? "Edited"
        : call.name === "fs_search"
          ? "Searched"
          : call.name === "exec_cmd"
            ? "Ran"
            : call.name === "graph_query"
              ? "Graph"
              : call.name === "web"
                ? "Web"
                : call.name;

  const trimmed = target.length > 68 ? `${target.slice(0, 68)}...` : target;
  if (!result) return `${prefix} ${trimmed} (running)`;
  if (!result.ok) return `${prefix} ${trimmed} (failed)`;
  if (call.name === "fs_edit" && result.output) {
    const m = result.output.match(/\(\+\d+\s+-\d+[^)]*\)/);
    if (m) return `${prefix} ${trimmed} ${m[0]}`;
  }
  return `${prefix} ${trimmed}`.trim();
}

export const ThoughtAccordion = memo(function ThoughtAccordion({
  thinking,
  durationSec,
  thinkingTokens,
}: {
  thinking: string;
  durationSec?: number;
  thinkingTokens?: number | null;
}) {
  const [open, setOpen] = useState(false);
  if (!thinking.trim()) return null;

  const estTokens = Math.max(1, Math.ceil(thinking.length / 3.7));
  const tokenLabel =
    typeof thinkingTokens === "number" && thinkingTokens > 0
      ? `${thinkingTokens.toLocaleString()} think tok`
      : `~${estTokens.toLocaleString()} think tok`;
  const label = durationSec
    ? `Thought for ${Math.max(1, Math.round(durationSec))}s`
    : "Reasoning trace";

  return (
    <div className="hairline-row">
      <button
        type="button"
        className="hairline-row-btn"
        onClick={() => setOpen((v) => !v)}
      >
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <span>{label}</span>
        </span>
        <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
          {tokenLabel} · {thinking.length.toLocaleString()} chars
        </span>
      </button>
      {open && <div className="hairline-row-body mono">{thinking}</div>}
    </div>
  );
});

export const ToolEventRow = memo(function ToolEventRow({
  item,
  matchingSnapshot,
  onRestoreSnapshot,
}: {
  item: TimelineToolItem;
  matchingSnapshot?: SnapshotEntry;
  onRestoreSnapshot?: (stepId: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const { call, result } = item;
  const label = summarizeToolRow(call, result);

  const snapMatch =
    matchingSnapshot ??
    (() => {
      const m = result?.output?.match(/snapshot=step_(\d+)/);
      return m ? { step_id: Number(m[1]) } : undefined;
    })();

  const statusPill = !result ? (
    <span className="pill">running</span>
  ) : result.ok ? (
    <span className="pill ok">ok</span>
  ) : (
    <span className="pill err">error</span>
  );

  return (
    <div className="hairline-row">
      <div className="hairline-row-btn" style={{ cursor: "default" }}>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            border: "none",
            background: "transparent",
            padding: 0,
            cursor: "pointer",
            textAlign: "left",
            flex: 1,
            minWidth: 0,
          }}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <span
            className="mono"
            style={{
              fontSize: 12,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {label}
          </span>
        </button>
        <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          {call.name === "fs_edit" &&
            result?.ok &&
            snapMatch &&
            onRestoreSnapshot && (
              <button
                type="button"
                className="icon-btn"
                title={`Restore step ${snapMatch.step_id}`}
                onClick={() => onRestoreSnapshot(snapMatch.step_id)}
              >
                <RotateCcw size={12} />
                Restore Snapshot
              </button>
            )}
          {result?.scratch_path && (
            <span className="pill mono" title={result.scratch_path}>
              scratch
            </span>
          )}
          {statusPill}
        </div>
      </div>
      {open && (
        <div className="hairline-row-body mono">
          <div style={{ color: "var(--text-muted)", marginBottom: 6 }}>
            args: {JSON.stringify(call.arguments)}
          </div>
          {result?.error && (
            <div style={{ color: "var(--err)", marginBottom: 6 }}>
              ERROR: {result.error}
            </div>
          )}
          {result?.output && <div>{result.output}</div>}
        </div>
      )}
    </div>
  );
});

export function PermissionBar({
  prompt,
  onResolve,
}: {
  prompt: PermissionPrompt;
  onResolve: (scope: ApprovalScope, note?: string) => void;
}) {
  const [note, setNote] = useState("");
  const diffLines = prompt.diff_preview
    ? classifyDiffLines(prompt.diff_preview)
    : [];

  return (
    <div className="permission-card" role="dialog" aria-label="Permission Required">
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
        }}
      >
        <div style={{ display: "inline-flex", alignItems: "center", gap: 7, fontWeight: 600 }}>
          <ShieldAlert size={16} color="var(--accent)" />
          <span>Approval Required · {prompt.action}</span>
        </div>
        <span className={`pill ${prompt.risk_level === "sensitive" ? "err" : "warn"}`}>
          {prompt.risk_level}
        </span>
      </div>

      <div className="mono" style={{ fontSize: 12.5 }}>
        {prompt.summary}
      </div>

      {diffLines.length > 0 && (
        <div className="diff-view mono">
          {diffLines.map((ln, idx) => (
            <div key={idx} className={`diff-line ${ln.kind}`}>
              {ln.text}
            </div>
          ))}
        </div>
      )}

      <input
        type="text"
        className="input-line"
        placeholder="Optional note to agent when denying (e.g. 'Use pytest -k auth instead')..."
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />

      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button
          type="button"
          className="icon-btn primary"
          onClick={() => onResolve("once")}
        >
          Allow Once
        </button>
        <button
          type="button"
          className="icon-btn"
          onClick={() => onResolve("session")}
        >
          Allow Session
        </button>
        <button
          type="button"
          className="icon-btn"
          onClick={() => onResolve("always")}
        >
          Always Allow
        </button>
        <button
          type="button"
          className="icon-btn"
          style={{ color: "var(--err)" }}
          onClick={() => onResolve("deny", note.trim() || undefined)}
        >
          Deny
        </button>
      </div>
    </div>
  );
}
